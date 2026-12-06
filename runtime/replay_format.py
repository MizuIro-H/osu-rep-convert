"""Local-only Stable osu!standard replay reader and writer."""
from dataclasses import dataclass
from hashlib import md5
from io import BytesIO
import json
import lzma
from pathlib import Path
import struct

V2 = 1 << 29
HD = 1 << 3
FIRST_LAZER = 30000000
STABLE_VERSION = 20260101
LIMIT = 16 * 1024 * 1024
FRAME_LIMIT = 64 * 1024 * 1024
V1_LIMIT = 2_147_483_647
V1_LIMIT_MESSAGE = 'ScoreV1 重算总分超过 .osr 的上限 2,147,483,647，未写出回放。可改选 ScoreV2 重新计算。'
STAT_FMT = "<6HiHB"
STAT_SIZE = struct.calcsize(STAT_FMT)


def packed(fmt, *values):
    return struct.pack(fmt, *values)


def take(stream, size):
    if size < 0 or size > LIMIT:
        raise ValueError("回放的数据长度无效。")
    result = stream.read(size)
    if len(result) != size:
        raise ValueError("回放文件不完整。")
    return result


def unpack(stream, fmt):
    result = struct.unpack(fmt, take(stream, struct.calcsize(fmt)))
    return result[0] if len(result) == 1 else result


def string(stream):
    tag = unpack(stream, "<B")
    if tag == 0:
        return ""
    if tag != 11:
        raise ValueError("无法识别回放的字符串格式。")
    size = 0
    for shift in range(0, 35, 7):
        part = unpack(stream, "<B")
        size |= (part & 127) << shift
        if part < 128:
            return take(stream, size).decode("utf-8")
    raise ValueError("回放的字符串长度无效。")


def enc(value):
    if not value:
        return b"\0"
    data = value.encode("utf-8")
    out = bytearray([11])
    size = len(data)
    while size >= 128:
        out.append((size & 127) | 128)
        size >>= 7
    out.append(size)
    return bytes(out) + data


def decompress(blob, limit):
    if len(blob) < 13:
        raise ValueError("LZMA 数据不完整。")
    declared = int.from_bytes(blob[5:13], "little")
    unknown = declared == (1 << 64) - 1
    if not unknown and declared > limit:
        raise ValueError("回放解压后超过大小上限。")
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE, memlimit=128 * 1024 * 1024)
    data = decoder.decompress(blob, max_length=(limit + 1 if unknown else declared))
    if (unknown and (len(data) > limit or not decoder.eof)) or (not unknown and len(data) != declared):
        raise ValueError("LZMA 数据长度不符。")
    return data


@dataclass
class Replay:
    path: Path
    version: int
    beatmap: str
    user: str
    stats: tuple
    mods: int
    hp: str
    stamp: int
    frames: bytes
    metadata: dict | None

    @classmethod
    def read(cls, path):
        with path.open("rb") as f:
            data = f.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError("仅支持 16 MiB 以内的 .osr 文件。")
        r = BytesIO(data)
        mode, version = unpack(r, "<Bi")
        if mode != 0:
            raise ValueError("实验版仅支持 osu!standard。")
        if not 20140721 <= version < 40000000 or version == FIRST_LAZER:
            raise ValueError("这个回放版本不受支持。")
        beatmap, user, _ = string(r), string(r), string(r)
        if len(beatmap) != 32:
            raise ValueError("回放缺少谱面 MD5。")
        stats = unpack(r, STAT_FMT)
        mods = unpack(r, "<I")
        hp = string(r)
        stamp = unpack(r, "<q")
        frames = take(r, unpack(r, "<i"))
        if not frames:
            raise ValueError("这份 .osr 只有成绩，没有回放帧。")
        unpack(r, "<q")
        meta = None
        if version >= FIRST_LAZER:
            meta = json.loads(decompress(take(r, unpack(r, "<i")), 1024 * 1024))
            if not isinstance(meta, dict):
                raise ValueError("无法读取 Lazer 成绩元数据。")
        if r.read(1):
            raise ValueError("文件尾有实验版不支持的数据。")
        return cls(path, version, beatmap, user, stats, mods, hp, stamp, frames, meta)

    def stable_bytes(self, stats, mods, *, hp=""):
        version = self.version if self.metadata is None else STABLE_VERSION
        if not mods & V2 and (type(stats[6]) is not int or not 0 <= stats[6] <= V1_LIMIT):
            raise ValueError(V1_LIMIT_MESSAGE if stats[6] > V1_LIMIT else '无效的 ScoreV1 总分。')
        encoded_stats = packed(STAT_FMT, *stats)
        kind = b"MUG-local-SV2\0" if mods & V2 else b"MUG-local-SV1\0"
        local_id = md5(kind + enc(self.beatmap) + enc(self.user) + packed("<qI", self.stamp, mods)
                       + encoded_stats + self.frames).hexdigest()
        # Copy the compressed input-frame block verbatim. No online score ID or Lazer metadata.
        return b"".join((packed("<Bi", 0, version), enc(self.beatmap), enc(self.user),
                         enc(local_id), encoded_stats, packed("<I", mods), enc(hp),
                         packed("<qi", self.stamp, len(self.frames)), self.frames, packed("<q", 0)))
