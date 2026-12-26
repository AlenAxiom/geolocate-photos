#!/usr/bin/env python3
"""用本机 FFmpeg 从图片或视频导出一张 PNG，可裁剪、镜像、提亮和缩放。"""
import argparse
import contextlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


@contextlib.contextmanager
def literal(path):
    """FFmpeg reads a name like frame%02d.jpg as a numbered sequence and opens a neighbour. Hide such names."""
    path = path.resolve()
    if "%" not in str(path):
        yield str(path)
        return
    with tempfile.TemporaryDirectory() as folder:
        alias = Path(folder)/("source"+path.suffix.replace("%", ""))
        try:
            alias.symlink_to(path)
        except OSError:  # Windows without the right to make links.
            shutil.copyfile(path, alias)
        yield str(alias)


def strip_metadata(png):
    # Some FFmpeg builds copy frame side data despite -map_metadata -1.
    result = bytearray(png[:8])
    i = 8
    while i+12 <= len(png):
        size = int.from_bytes(png[i:i+4], "big")
        kind = png[i+4:i+8]
        end = i+size+12  # length + kind + payload + CRC
        if end > len(png):
            break
        if kind not in (b"eXIf", b"tEXt", b"iTXt", b"zTXt", b"tIME"):
            result.extend(png[i:end])
        if kind == b"IEND":
            return result
        i = end
    raise ValueError("FFmpeg 返回的 PNG 不完整")


def filters(a):
    # Reject rather than silently clamping a crop that goes past the right/bottom edge.
    vf = ["format=rgb24"]
    if a.crop:
        x, y, w, h = a.crop
        if min(x, y) < 0 or min(w, h) < 1:
            raise ValueError("裁剪需要非负起点和正宽高")
        vf.append(f"crop=w='if(gte(iw,{x+w}),{w},0)':h='if(gte(ih,{y+h}),{h},0)':x={x}:y={y}:exact=1")
    if a.hflip:
        vf.append("hflip")
    if not (.1 <= a.gamma <= 5 and -1 <= a.brightness <= 1 and .1 <= a.contrast <= 3):
        raise ValueError("gamma 范围 0.1–5，亮度 -1–1，对比度 0.1–3")
    if (a.gamma, a.brightness, a.contrast) != (1, 0, 1):
        vf.extend(["format=yuv444p",
                   f"eq=gamma={a.gamma}:brightness={a.brightness}:contrast={a.contrast}"])
    if not .05 <= a.scale <= 20:
        raise ValueError("--scale 范围 0.05–20，可用小数，小于 1 为缩小")
    if a.scale > 8 and not (a.crop and a.crop[2]*a.crop[3]*a.scale**2 <= 1e8):
        raise ValueError("超过 8 倍时需配合 --crop，且输出不超过 1 亿像素")
    if a.scale != 1:
        size = ":".join(f"'max(1,round({side}*{a.scale:.6f}))'" for side in ("iw", "ih"))
        vf.append(f"scale={size}:flags=lanczos")
    return ",".join(vf)


def main():
    p = argparse.ArgumentParser(description=__doc__+" 只写新文件，顺序为解码、裁剪、翻转、调光、缩放。")
    p.add_argument("source", type=Path, help="本地图片或视频")
    p.add_argument("dest", type=Path, help="另存为新的 .png 文件")
    p.add_argument("--time", type=float, default=None, help="视频取帧时间，秒")
    p.add_argument("--crop", nargs=4, type=int, metavar=("X", "Y", "W", "H"), help="左上角起算的像素坐标和宽高")
    p.add_argument("--hflip", action="store_true", help="水平翻转")
    p.add_argument("--gamma", type=float, default=1, help="大于 1 提亮暗部，默认 1")
    p.add_argument("--brightness", type=float, default=0, help="亮度偏移，默认 0")
    p.add_argument("--contrast", type=float, default=1, help="对比度，默认 1")
    p.add_argument("--scale", type=float, default=1,
                   help="Lanczos 插值倍率，可用小数，默认 1。超过 8 需配合 --crop，最大 20")
    a = p.parse_args()
    program = shutil.which("ffmpeg")
    if not program:
        p.error("缺少 FFmpeg，请先从 https://ffmpeg.org/download.html 安装并加入 PATH")
    if not a.source.is_file() or a.dest.suffix.lower() != ".png":
        p.error("需要本地源文件和 .png 输出路径")
    if a.dest.exists() or a.dest.is_symlink():
        p.error("目标已存在，请改用新的输出路径")
    cmd = [program, "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file,pipe"]
    if a.time is not None:
        if not 0 <= a.time < float("inf"):
            p.error("取帧时间须为非负有限数")
        cmd.extend(["-ss", str(a.time)])
    try:
        def export(vf):
            with literal(a.source) as source:
                return subprocess.run([*cmd, "-i", source, "-frames:v", "1", "-map_metadata", "-1",
                                       "-an", "-sn", "-vf", vf, "-c:v", "png", "-f", "image2pipe", "pipe:1"],
                                      capture_output=True, timeout=90)
        result = export(filters(a))
        if result.returncode or not result.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
            # The size after any rotation, which is what --crop refers to.
            whole = export("format=rgb24").stdout if a.crop else b""
            if whole.startswith(b"\x89PNG\r\n\x1a\n"):
                width, height = (int.from_bytes(whole[i:i+4], "big") for i in (16, 20))
                x, y, w, h = a.crop
                if x+w > width or y+h > height:
                    raise ValueError(f"裁剪越界，图片宽 {width}、高 {height}，--crop 要到横 {x+w}、纵 {y+h}。四个数依次是左、上、宽、高")
            detail = result.stderr.decode("utf-8", "replace").strip()[-400:]
            raise ValueError("无法解码、裁剪越界或取帧超出时长。"+detail)
        data = strip_metadata(result.stdout)
        with a.dest.open("xb") as out:
            out.write(data)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        p.error(str(exc))
    print(f"已写入 {a.dest}。本图仅作识图副本，坐标、方向与元数据判断请回看原件。", file=sys.stderr)


if __name__ == "__main__":
    main()
