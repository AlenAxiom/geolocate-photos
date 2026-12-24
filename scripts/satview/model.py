"""用 NumPy 运行 SigLIP 结构的图文模型。权重另行下载，只读 safetensors，不需要 PyTorch。"""
import hashlib
import heapq
import json
import re
import struct
import unicodedata
import urllib.request
from http.client import HTTPException

from terrain import optional

SIDE, PATCH, HEADS, WORDS = 224, 16, 12, 64
MODELS = {
    "siglip2": dict(
        title="SigLIP 2 base，Google 的通用模型，懂中文等多种语言", chinese=True, pad=0,
        license="Apache-2.0", page="https://huggingface.co/google/siglip2-base-patch16-224",
        sites={"modelscope": "https://www.modelscope.cn/models/google/siglip2-base-patch16-224/resolve/master/",
               "huggingface": "https://huggingface.co/google/siglip2-base-patch16-224/resolve/main/"},
        files={"tokenizer.json": (34363039, "cb9140fae3ac5122c972d37adf83e1248471a38147ad76f8215c8872c6fd8322"),
               "model.safetensors": (1500800904, "612923381c76ec5a9bed335d1c48827e3f2e506ac31b044b63b2031fadee6a0b")}),
    "git-rsclip": dict(
        title="Git-RSCLIP-base，在遥感图上训练，只懂英文，用来对比", chinese=False, pad=1,
        license="权重页标 Apache-2.0。作者的 GitHub 仓库标 MIT，又写有“代码仅供学术用途”，介意就用 siglip2",
        page="https://huggingface.co/lcybuaa/Git-RSCLIP-base",
        sites={"modelscope": "https://www.modelscope.cn/models/lcybuaa1111/Git-RSCLIP-base/resolve/master/",
               "huggingface": "https://huggingface.co/lcybuaa/Git-RSCLIP-base/resolve/main/"},
        files={"tokenizer.json": (2399357, "c6e405cb7c670d56636a9402c81023a55bc6c3c53d89cf02b92f5c5005bfe920"),
               "model.safetensors": (406360284, "f412d26aab23cf124c83216cbbeee848aac7e6a7afa0e2966101373cf30dc1ca")}),
}
ENGLISH = ("a remote sensing image of {}", "a satellite photo of {}", "an aerial view of {}")
CHINESE = ("{}", "{}的卫星图", "从空中俯拍的{}")


def megabytes(name):
    return round(sum(size for size, _ in MODELS[name]["files"].values())/1.e6)


def checksum(path):
    mark = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(1 << 22):
            mark.update(block)
    return mark.hexdigest()


def fetch(name, root, site, yes, timeout):
    """Nothing is downloaded without yes. A file with the wrong checksum is never kept under its final name."""
    spec, folder = MODELS[name], root/name
    todo = []
    for file, (size, digest) in spec["files"].items():
        path = folder/file
        if not (path.is_file() and path.stat().st_size == size and checksum(path) == digest):
            todo.append(file)
    result = {"model": name, "title": spec["title"], "license": spec["license"], "page": spec["page"],
              "folder": str(folder), "from": spec["sites"][site],
              "download_mb": round(sum(spec["files"][f][0] for f in todo)/1.e6)}
    if not todo:
        return dict(result, status="已就绪，校验值相符")
    if not yes:
        return dict(result, status="还没下载。先把大小、来源和许可告诉用户，同意后加 --yes 再运行")
    folder.mkdir(parents=True, exist_ok=True)
    for file in todo:
        size, digest = spec["files"][file]
        part = folder/(file+".part")
        start = part.stat().st_size if part.is_file() else 0
        if start >= size:
            part.unlink()
            start = 0
        req = urllib.request.Request(spec["sites"][site]+file, headers={
            "User-Agent": "GeolocatePhotosSkill/1.0", **({"Range": f"bytes={start}-"} if start else {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as src:
                with part.open("ab" if start and src.status == 206 else "wb") as dst:
                    while block := src.read(1 << 20):
                        dst.write(block)
                        if dst.tell() > size:
                            raise ValueError(f"{file} 比预期大，已停止")
        except (OSError, HTTPException) as exc:
            raise ValueError(f"模型下载中断（{type(exc).__name__}）。再运行同一条命令会从断处继续") from exc
        if part.stat().st_size != size:
            raise ValueError(f"{file} 没下完，再运行同一条命令会从断处继续")
        if checksum(part) != digest:
            part.unlink()
            raise ValueError(f"{file} 的 SHA-256 与记录不符，已删除，没有使用")
        part.replace(folder/file)
    return dict(result, status="下载完成，校验值相符")


# Text to token numbers.

class Unigram:
    """Most probable split of each word into listed pieces."""

    def __init__(self, data):
        self.score = {piece: (k, s) for k, (piece, s) in enumerate(data["model"]["vocab"])}
        self.longest = max(map(len, self.score))
        self.floor = min(s for _, s in self.score.values())-10

    def __call__(self, text):
        text = unicodedata.normalize("NFKC", text).lower()
        text = re.sub(r"[!-/:-@\[-`{-~]", "", text)
        ids = []
        for word in text.split():
            word = "\u2581"+word
            best = [(0., 0, None)]+[(-1.e9, 0, None)]*len(word)
            for end in range(1, len(word)+1):
                for start in range(max(0, end-self.longest), end):
                    k, s = self.score.get(word[start:end], (None, self.floor))
                    if k is None and end-start > 1:
                        continue
                    if best[start][0]+s > best[end][0]:
                        best[end] = best[start][0]+s, start, k
            pieces, end = [], len(word)
            while end:
                _, start, k = best[end]
                pieces.append([k] if k is not None else self.raw(word[start:end]))
                end = start
            ids += [k for piece in reversed(pieces) for k in piece]
        return ids+[1]

    def raw(self, char):
        return [self.score[f"<0x{b:02X}>"][0] for b in char.encode()]


class Merges:
    """Byte-pair merging in the listed order."""

    def __init__(self, data):
        self.ids = data["model"]["vocab"]
        self.rank = {tuple(pair): k for k, pair in enumerate(data["model"]["merges"])}

    def __call__(self, text):
        parts = list(text.lower().replace(" ", "\u2581"))
        after = list(range(1, len(parts)+1))
        before = list(range(-1, len(parts)-1))
        queue = []

        def offer(i):
            j = after[i]
            if j < len(parts) and (parts[i], parts[j]) in self.rank:
                heapq.heappush(queue, (self.rank[parts[i], parts[j]], i, parts[i], parts[j]))
        for i in range(len(parts)):
            offer(i)
        while queue:
            _, i, a, b = heapq.heappop(queue)
            j = after[i] if parts[i] == a else len(parts)
            if j >= len(parts) or parts[j] != b:
                continue
            parts[i], parts[j] = a+b, None
            after[i] = after[j]
            if after[j] < len(parts):
                before[after[j]] = i
            offer(i)
            if before[i] >= 0:
                offer(before[i])
        ids = []
        for part in parts:
            if part is not None:
                ids += [self.ids[part]] if part in self.ids else [self.ids[f"<0x{b:02X}>"] for b in part.encode()]
        return ids+[1]


# The two encoders. Shapes follow the names stored in the weight file.

class Model:
    def __init__(self, name, root):
        self.np = np = optional("numpy")
        self.name, self.spec = name, MODELS[name]
        folder = root/name
        for file, (size, _) in self.spec["files"].items():
            if not (folder/file).is_file() or (folder/file).stat().st_size != size:
                raise ValueError(f"缺少模型 {name}（约 {megabytes(name)} MB）。看清大小和许可后用 satrank.py fetch-model {name} 取，"
                                 "或改用不需要模型的 --look、--color")
        path = folder/"model.safetensors"
        with path.open("rb") as f:
            length = struct.unpack("<Q", f.read(8))[0]
            if length > 1 << 24:
                raise ValueError("模型文件头异常")
            self.index = json.loads(f.read(length))
        self.data = np.memmap(path, dtype=np.uint8, mode="r", offset=8+length)
        self.folder, self.words, self.kept = folder, None, {}
        self.id = f"{name}/{self.spec['files']['model.safetensors'][1][:16]}"

    def get(self, name, rows=None):
        """One weight as float32. Rows picks lines of a big table without reading the rest."""
        if name in self.kept:
            return self.kept[name]
        info = self.index[name]
        kind = {"F16": self.np.float16, "F32": self.np.float32}[info["dtype"]]
        a, b = info["data_offsets"]
        table = self.data[a:b].view(kind).reshape(info["shape"])
        if rows is not None:
            return self.np.asarray(table[rows], dtype=self.np.float32)
        self.kept[name] = self.np.array(table, dtype=self.np.float32)
        return self.kept[name]

    def linear(self, x, name):
        return x @ self.get(name+".weight").T+self.get(name+".bias")

    def norm(self, x, name):
        x = x-x.mean(axis=-1, keepdims=True)
        x /= self.np.sqrt((x*x).mean(axis=-1, keepdims=True)+1.e-6)
        return x*self.get(name+".weight")+self.get(name+".bias")

    def mlp(self, x, name):
        """GELU in its tanh form."""
        x = self.linear(x, name+".fc1")
        x *= .5*(1+self.np.tanh(.7978845608*(x+.044715*x*x*x)))
        return self.linear(x, name+".fc2")

    def attend(self, q, k, v):
        """Scaled dot products over twelve heads. Inputs are batch, tokens, width."""
        np = self.np

        def split(x):
            return x.reshape(len(x), x.shape[1], HEADS, -1).transpose(0, 2, 1, 3)
        q, k, v = split(q), split(k), split(v)
        w = q @ k.transpose(0, 1, 3, 2)
        w /= q.shape[-1]**.5
        w -= w.max(axis=-1, keepdims=True)
        np.exp(w, out=w)
        w /= w.sum(axis=-1, keepdims=True)
        x = (w @ v).transpose(0, 2, 1, 3)
        return x.reshape(len(x), x.shape[1], -1)

    def layers(self, x, side):
        n = 1+max(int(m.group(1)) for m in (re.match(side+r"\.encoder\.layers\.(\d+)\.", k) for k in self.index) if m)
        for i in range(n):
            at = f"{side}.encoder.layers.{i}."
            y = self.norm(x, at+"layer_norm1")
            y = self.attend(*(self.linear(y, f"{at}self_attn.{k}_proj") for k in "qkv"))
            x = x+self.linear(y, at+"self_attn.out_proj")
            x = x+self.mlp(self.norm(x, at+"layer_norm2"), at+"mlp")
        return x

    def unit(self, x):
        return x/self.np.linalg.norm(x, axis=-1, keepdims=True)

    def pictures(self, batch):
        """Unit vectors for uint8 pictures of 224 pixels, shape count, side, side, 3."""
        np = self.np
        x = np.asarray(batch, dtype=np.float32)/127.5-1
        n = SIDE//PATCH
        # One token per 16-pixel patch, colour first as in the stored kernel.
        x = x.reshape(len(x), n, PATCH, n, PATCH, 3).transpose(0, 1, 3, 5, 2, 4).reshape(len(x), n*n, -1)
        at = "vision_model."
        kernel = self.get(at+"embeddings.patch_embedding.weight")
        x = x @ kernel.reshape(len(kernel), -1).T+self.get(at+"embeddings.patch_embedding.bias")
        x = x+self.get(at+"embeddings.position_embedding.weight")
        x = self.norm(self.layers(x, "vision_model"), at+"post_layernorm")
        # A learned query gathers the patches into one vector.
        q, k, v = np.split(self.get(at+"head.attention.in_proj_weight"), 3)
        bq, bk, bv = np.split(self.get(at+"head.attention.in_proj_bias"), 3)
        probe = np.repeat(self.get(at+"head.probe"), len(x), axis=0)
        y = self.linear(self.attend(probe @ q.T+bq, x @ k.T+bk, x @ v.T+bv), at+"head.attention.out_proj")
        y = y+self.mlp(self.norm(y, at+"head.layernorm"), at+"head.mlp")
        return self.unit(y[:, 0])

    def tokens(self, text):
        if self.words is None:
            data = json.loads((self.folder/"tokenizer.json").read_text("utf-8"))
            self.words = Unigram(data) if data["model"]["type"] == "Unigram" else Merges(data)
        ids = self.words(text)
        if len(ids) > WORDS:
            raise ValueError(f"描述太长，模型最多读约 {WORDS-1} 个词块")
        return ids+[self.spec["pad"]]*(WORDS-len(ids))

    def texts(self, lines):
        np, at = self.np, "text_model."
        ids = np.array([self.tokens(line) for line in lines])
        x = self.get(at+"embeddings.token_embedding.weight", ids)+self.get(at+"embeddings.position_embedding.weight")
        x = self.norm(self.layers(x, "text_model"), at+"final_layer_norm")
        return self.unit(self.linear(x[:, -1], at+"head"))

    def phrase(self, text):
        """One description, averaged over a few ways of saying that it is seen from above."""
        text = " ".join(text.split())
        han = bool(re.search("[\u2e80-\u9fff\uf900-\ufaff]", text))
        if not text:
            raise ValueError("描述不能为空")
        if han and not self.spec["chinese"]:
            raise ValueError(f"{self.name} 只懂英文，请把描述译成英文，如 --text 'a running track with red surface'，或用 --model siglip2")
        return self.unit(self.texts([t.format(text) for t in (CHINESE if han else ENGLISH)]).mean(axis=0))


def turns(np, picture):
    """A top-down reference has no fixed up direction."""
    return np.stack([np.rot90(picture, k) for k in range(4)])
