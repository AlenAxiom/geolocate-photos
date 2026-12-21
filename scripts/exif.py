#!/usr/bin/env python3
"""只读检查照片元数据。优先 ExifTool，可强制使用有限的纯 Python 解析器。"""
import argparse
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess

# Read only common fields useful for geolocation, not private serial numbers.
IFD0 = {0x100: "ImageWidth", 0x101: "ImageHeight", 0x10f: "Make", 0x110: "Model",
        0x112: "Orientation", 0x131: "Software", 0x132: "ModifyDate",
        0x8769: "ExifIFD", 0x8825: "GPSIFD"}
EXIF = {0x829a: "ExposureTime", 0x829d: "FNumber", 0x8827: "ISO",
        0x9003: "DateTimeOriginal", 0x9004: "CreateDate", 0x9010: "OffsetTime",
        0x9011: "OffsetTimeOriginal", 0x9012: "OffsetTimeDigitized", 0x920a: "FocalLength",
        0xa002: "ExifImageWidth", 0xa003: "ExifImageHeight",
        0xa405: "FocalLengthIn35mmFormat", 0xa434: "LensModel"}
GPS = {1: "GPSLatitudeRef", 2: "GPSLatitude", 3: "GPSLongitudeRef", 4: "GPSLongitude",
       5: "GPSAltitudeRef", 6: "GPSAltitude", 7: "GPSTimeStamp",
       16: "GPSImgDirectionRef", 17: "GPSImgDirection", 18: "GPSMapDatum",
       29: "GPSDateStamp", 31: "GPSHPositioningError"}
LIMIT = 32*1024**2


def extract(data):
    """Return the TIFF block or empty bytes when a supported image has no EXIF."""
    if data.startswith((b"II*\0", b"MM\0*")):
        return data
    if data.startswith(b"\xff\xd8"):
        i = 2
        while i < len(data) and data[i] == 255:
            while i < len(data) and data[i] == 255:
                i += 1
            if i == len(data):
                break
            kind = data[i]
            i += 1
            if kind in (0xda, 0xd9):
                return b""
            if kind == 1 or 0xd0 <= kind <= 0xd8:
                continue
            size = int.from_bytes(data[i:i+2], "big")
            if size < 2 or i+size > len(data):
                break
            if kind == 0xe1 and data[i+2:i+8] == b"Exif\0\0":
                return data[i+8:i+size]
            i += size
        raise ValueError("JPEG 头不完整或异常")
    png = data.startswith(b"\x89PNG\r\n\x1a\n")
    webp = data.startswith(b"RIFF") and data[8:12] == b"WEBP"
    if png or webp:
        i = 8 if png else 12
        while i+8 <= len(data):
            if png:
                size = int.from_bytes(data[i:i+4], "big")
                kind = data[i+4:i+8]
            else:
                kind = data[i:i+4]
                size = int.from_bytes(data[i+4:i+8], "little")
            if i+8+size > len(data):
                raise ValueError("PNG/WebP 数据块不完整")
            if kind == (b"eXIf" if png else b"EXIF"):
                block = data[i+8:i+8+size]
                return block[6:] if block.startswith(b"Exif\0\0") else block
            if kind == b"IEND":
                break
            i += 8+size+(4 if png else size % 2)
        return b""
    raise ValueError("内置解析器只支持 JPEG、经典 TIFF、PNG eXIf 和 WebP EXIF。HEIC、RAW 等请使用 ExifTool")


def parse_tiff(data):
    if not data:
        return {}
    if data[:4] not in (b"II*\0", b"MM\0*"):
        raise ValueError("EXIF 缺少标准 TIFF 头")
    endian = "<" if data[:2] == b"II" else ">"
    sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 9: 4, 10: 8}

    def read(fmt, pos):
        if pos < 0 or pos+struct.calcsize(endian+fmt) > len(data):
            raise ValueError("EXIF 偏移越界")
        return struct.unpack_from(endian+fmt, data, pos)

    def directory(pos, index):
        if not isinstance(pos, int) or pos < 8:
            raise ValueError("无效 EXIF 目录指针")
        count = read("H", pos)[0]
        if count > 4096 or pos+2+12*count > len(data):
            raise ValueError("EXIF 目录不完整或过大")
        tags = {}
        for i in range(count):
            entry = pos+2+12*i
            tag, typ, n = read("HHI", entry)
            if tag not in index or typ not in sizes or not 1 <= n <= 4096:
                continue
            size = n*sizes[typ]
            ptr = entry+8 if size <= 4 else read("I", entry+8)[0]
            if ptr+size > len(data):
                raise ValueError("EXIF 字段越界")
            if typ == 2:
                value = data[ptr:ptr+size].split(b"\0")[0].decode("utf-8", "replace").strip()
            elif typ in (5, 10):
                nums = read(("II" if typ == 5 else "ii")*n, ptr)
                value = [x/y if y else None for x, y in zip(nums[::2], nums[1::2])]
                value = value[0] if len(value) == 1 else value
            else:
                nums = read({1:"B", 3:"H", 4:"I", 9:"i"}[typ]*n, ptr)
                value = nums[0] if n == 1 else list(nums)
            tags[index[tag]] = value
        return tags

    fields = directory(read("I", 4)[0], IFD0)
    for name, table in [("ExifIFD", EXIF), ("GPSIFD", GPS)]:
        if name in fields:
            fields.update(directory(fields.pop(name), table))
    for name, ref, bound in [("GPSLatitude", "NS", 90), ("GPSLongitude", "EW", 180)]:
        dms = fields.pop(name, None)
        side = fields.get(name+"Ref")
        if dms is not None:
            if (isinstance(dms, list) and len(dms) == 3
                    and all(isinstance(x, (int, float)) and x >= 0 for x in dms)
                    and dms[1] < 60 and dms[2] < 60 and side in tuple(ref)):
                degrees = dms[0]+dms[1]/60+dms[2]/3600
                if degrees <= bound:
                    fields[name] = round(degrees if side == ref[0] else -degrees, 9)
                    continue
            fields[name+"Raw"] = dms
    if isinstance(fields.get("GPSAltitude"), (int, float)) and fields.get("GPSAltitudeRef") == 1:
        fields["GPSAltitude"] *= -1
    return fields


def builtin(path):
    if path.stat().st_size > LIMIT:
        raise ValueError("文件超过内置解析器 32 MiB 上限，请使用 ExifTool")
    return parse_tiff(extract(path.read_bytes()))


def exiftool(program, path):
    keys = (set(IFD0.values()) | set(EXIF.values()) | set(GPS.values()) |
            {"FileType", "GPSDateTime", "SubSecDateTimeOriginal", "Warning", "Error"})
    keys -= {"GPSIFD", "ExifIFD"}
    cmd = [program, "-j", "-n", *["-"+k for k in sorted(keys)], str(path.resolve())]
    result = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=20)
    if result.returncode:
        raise ValueError("ExifTool 读取失败。"+(result.stderr.strip() or result.stdout.strip())[:300])
    fields = json.loads(result.stdout)[0]
    fields.pop("SourceFile", None)
    if fields.get("Error"):
        raise ValueError(str(fields["Error"]))
    return fields


def inspect(path, force_builtin=False):
    if not path.is_file():
        raise ValueError("请传入可读取的本地图片文件")
    warnings = ["EXIF 可被改写、伪造或清除。GPS、方向、拍摄时间均需用画面或独立资料复核。"]
    program = shutil.which("exiftool") if not force_builtin else None
    if program:
        try:
            fields = exiftool(program, path)
        except (ValueError, OSError, subprocess.TimeoutExpired, IndexError) as exc:
            warnings.append(f"ExifTool 出错，改用内置解析。{exc}")
            program = None
    if not program:
        fields = builtin(path)
        warnings.append("内置模式只读常见 EXIF，不解析 XMP、厂商字段等。")
    result = {"backend": "exiftool" if program else "builtin", "fields": fields, "warnings": warnings}
    lat, lon = fields.get("GPSLatitude"), fields.get("GPSLongitude")
    if (isinstance(lat, (int, float)) and isinstance(lon, (int, float))
            and -90 <= lat <= 90 and -180 <= lon <= 180):
        result["coordinates"] = {"lat": lat, "lon": lon}
        if lat == 0 and lon == 0:
            warnings.append("零坐标可能是占位值。")
        if fields.get("GPSLatitudeRef") not in ("N", "S") or fields.get("GPSLongitudeRef") not in ("E", "W"):
            warnings.append("未见完整的方向标记，核对坐标正负号和元数据来源。")
        if "GPSMapDatum" in fields and "WGS84" not in re.sub("[ -]", "", str(fields["GPSMapDatum"]).upper()):
            warnings.append("坐标基准并非明确的 WGS84，请核对后使用。")
    else:
        warnings.append("未读取到完整有效的 GPS 坐标，可能是截图、转存、脱敏或格式不支持。")
    if fields.get("DateTimeOriginal") and not fields.get("OffsetTimeOriginal"):
        warnings.append("拍摄时间缺少 UTC 偏移，不宜直接与 UTC 航迹或太阳位置对照。")
    if fields.get("GPSImgDirectionRef") == "M":
        warnings.append("方向基准为磁北，需按当地与日期换算到真北。")
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__+" EXIF 可以伪造，输出可能包含敏感坐标。")
    p.add_argument("image", type=Path, help="本地原图，文件名以 - 开头时使用 --")
    p.add_argument("--builtin", action="store_true", help="跳过 ExifTool，内置支持 JPEG/TIFF/PNG/WebP 常见 EXIF")
    a = p.parse_args()
    try:
        result = inspect(a.image, a.builtin)
        print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    except (ValueError, OSError, struct.error, TypeError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
