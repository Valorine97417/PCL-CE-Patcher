#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PCL CE 补丁工具
对 PCL2_CE_Release_x64.exe（.NET 单文件包）做两处 IL 补丁：

1. 解除地区限制：PCL.Core.dll -> PCL.Core.App.Region.RegionPolicy.Evaluate
   恒返回 RegionAssessment(true, "region-policy-bypassed")，放行所有地区。

2. 解除首次登录正版验证：Plain Craft Launcher 2.dll -> PCL.ProfileUi.CanCreateOtherProfile
   恒返回 true，使「新建档案」直接提供 第三方验证 / 离线验证 选项。

用法:
    python patch_pcl_ce.py <原版 exe> [输出 exe]
依赖:
    pip install dnfile
"""
import argparse
import os
import struct
import sys

try:
    import dnfile
except ImportError:
    print("缺少依赖 dnfile，请先执行: pip install dnfile", file=sys.stderr)
    sys.exit(2)

# .NET 单文件 bundle 头部偏移在 apphost 中的占位符位置（PCL CE 2.15.1 x64）
PLACEHOLDER_OFF = 0x24F38

# 目标方法定位
TARGET_CORE_TYPE = "PCL.Core.App.Region.RegionPolicy"
TARGET_CORE_METHOD = "Evaluate"
TARGET_MAIN_TYPE = "PCL.ProfileUi"
TARGET_MAIN_METHOD = "CanCreateOtherProfile"


def read_7bit(data, pos):
    res = 0
    shift = 0
    while True:
        b = data[pos]
        pos += 1
        res |= (b & 0x7F) << shift
        if b < 0x80:
            break
        shift += 7
    return res, pos


def parse_bundle(data, header_off):
    """解析 .NET 单文件 bundle 头，返回 (entries, header_info)。"""
    pos = header_off
    major = struct.unpack_from("<q", data, pos)[0]
    pos += 8
    count = struct.unpack_from("<i", data, pos)[0]
    pos += 4
    id_len, pos = read_7bit(data, pos)
    bundle_id = data[pos:pos + id_len].decode("utf-8", "replace")
    pos += id_len
    deps_off, deps_size, rc_off, rc_size, flags = struct.unpack_from("<qqqqq", data, pos)
    pos += 40
    entries = {}
    for _ in range(count):
        off, size, csize = struct.unpack_from("<qqq", data, pos)
        pos += 24
        ftype = data[pos]
        pos += 1
        nlen, pos = read_7bit(data, pos)
        name = data[pos:pos + nlen].decode("utf-8", "replace")
        pos += nlen
        entries[name] = {"offset": off, "size": size, "csize": csize, "type": ftype}
    return entries, {"major": major, "count": count, "bundle_id": bundle_id}


def load_dn(blob, tmp_name):
    """用 dnfile 解析内存中的 DLL 字节。"""
    tmp = os.path.join(os.environ.get("TEMP", "."), tmp_name)
    with open(tmp, "wb") as f:
        f.write(blob)
    return dnfile.dnPE(tmp), tmp


def find_method(pe, type_full_name, method_name):
    """在 dnfile 解析结果里按类型全名 + 方法名找方法，返回 (rva, flags)。"""
    for t in pe.net.mdtables.TypeDef.rows:
        full = (str(t.TypeNamespace) + "." if t.TypeNamespace else "") + str(t.TypeName)
        if full == type_full_name:
            for m in t.MethodList:
                if str(m.row.Name) == method_name:
                    return m.row.Rva, m.row
    return None, None


def rva_to_off(pe, rva):
    return pe.get_offset_from_rva(rva)


def patch_main_dll(dll: bytes):
    """补丁 2：CanCreateOtherProfile 恒返回 true（fat 方法头重写，原地等长）。"""
    pe, tmp = load_dn(dll, "pcl_patch_main.dll")
    try:
        rva, row = find_method(pe, TARGET_MAIN_TYPE, TARGET_MAIN_METHOD)
        if rva is None:
            raise RuntimeError("找不到 %s::%s" % (TARGET_MAIN_TYPE, TARGET_MAIN_METHOD))
        off = rva_to_off(pe, rva)
        if off % 4 != 0:
            raise RuntimeError("方法 RVA 未 4 字节对齐，无法写 fat 头")
        b0 = dll[off]
        if b0 & 3 == 3:
            flags = struct.unpack_from("<H", dll, off)[0]
            maxstack, codesize, lvsig = struct.unpack_from("<HII", dll, off + 2)
            total = 12 + codesize
        else:
            # 原版是 tiny 头: 0x9a (codeSize=38)
            codesize = b0 >> 2
            total = 1 + codesize
        # 已打过补丁的特征
        if dll[off + 1:off + 3] == b"\x17\x2a" or (b0 & 3 == 3 and codesize == 2):
            print("  [=] %s 已是补丁状态，跳过" % TARGET_MAIN_METHOD)
            return dll
        # 原版特征: 第一字节 0x9a，紧跟 call (0x28)
        if b0 != 0x9A or dll[off + 1] != 0x28:
            raise RuntimeError("方法体与预期不符（不是 PCL CE 2.15.1 或已被其它工具修改）: %s" % dll[off:off + 8].hex())
        # 新方法体: fat 头(12B) + ldc.i4.1; ret，余下补 0
        body = struct.pack("<HHII", 0x3003, 8, 2, 0) + b"\x17\x2a"
        region = body + b"\x00" * (total - len(body))
        out = bytearray(dll)
        out[off:off + total] = region
        print("  [+] %s: RVA 0x%X, %d 字节 tiny 头 -> fat 头 ldc.i4.1; ret" % (TARGET_MAIN_METHOD, rva, total))
        return bytes(out)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def patch_core_dll(dll: bytes):
    """补丁 1：RegionPolicy.Evaluate 恒返回 RegionAssessment(true, "...")（fat 头原地重写）。"""
    pe, tmp = load_dn(dll, "pcl_patch_core.dll")
    try:
        rva, row = find_method(pe, TARGET_CORE_TYPE, TARGET_CORE_METHOD)
        if rva is None:
            raise RuntimeError("找不到 %s::%s" % (TARGET_CORE_TYPE, TARGET_CORE_METHOD))
        off = rva_to_off(pe, rva)
        b0 = dll[off]
        if b0 & 3 != 3:
            raise RuntimeError("Evaluate 不是 fat 方法头，版本不符")
        flags, maxstack, codesize, lvsig = struct.unpack_from("<HHII", dll, off)
        total = 12 + codesize
        # 已打过补丁：codesize == 12 且以 ldc.i4.1; ldstr 开头
        if codesize == 12 and dll[off + 12] == 0x17 and dll[off + 13] == 0x72:
            print("  [=] %s 已是补丁状态，跳过" % TARGET_CORE_METHOD)
            return dll
        code = dll[off + 12:off + 12 + codesize]
        # 从原始 IL 中复用 ldstr 与 newobj RegionAssessment 的 token
        ldstr_tok = None
        newobj_tok = None
        # 建立 MethodDef RVA -> 所在类型名 的映射，用于识别 newobj 的目标
        rva_owner = {}
        for t in pe.net.mdtables.TypeDef.rows:
            tname = str(t.TypeName)
            for m in t.MethodList:
                rva_owner[m.row.Rva] = (tname, str(m.row.Name))
        # 找 ldstr
        i = 0
        while i < len(code) - 5:
            if code[i] == 0x72:
                ldstr_tok = code[i + 1:i + 5]
                break
            i += 1
        # 找 newobj，其目标方法属于 RegionAssessment
        i = 0
        while i < len(code) - 5:
            if code[i] == 0x73:
                tok = struct.unpack_from("<I", code, i + 1)[0]
                ridx = tok & 0xFFFFFF
                if tok >> 24 == 0x06 and 1 <= ridx <= len(pe.net.mdtables.MethodDef.rows):
                    mrow = pe.net.mdtables.MethodDef.rows[ridx - 1]
                    owner = rva_owner.get(mrow.Rva)
                    if owner and owner[0] == "RegionAssessment":
                        newobj_tok = code[i + 1:i + 5]
                        break
            i += 1
        if not ldstr_tok or not newobj_tok:
            raise RuntimeError("无法在 Evaluate 原始 IL 中找到 ldstr / newobj RegionAssessment 构造 token")
        # 新 IL: ldc.i4.1; ldstr <tok>; newobj <ctor>; ret  => 12 字节
        il = b"\x17" + b"\x72" + ldstr_tok + b"\x73" + newobj_tok + b"\x2a"
        assert len(il) == 12
        hdr = struct.pack("<HHII", 0x3003, 2, len(il), 0)
        region = hdr + il + b"\x00" * (total - 12 - len(il))
        out = bytearray(dll)
        out[off:off + total] = region
        print("  [+] %s: RVA 0x%X, %d 字节 -> 返回 RegionAssessment(true)" % (TARGET_CORE_METHOD, rva, total))
        return bytes(out)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser(description="PCL CE 补丁工具：解除地区限制 + 首次登录正版验证限制")
    ap.add_argument("input", help="原版 PCL2_CE_Release_x64.exe")
    ap.add_argument("output", nargs="?", help="输出 exe（默认 <input>.patched.exe）")
    ap.add_argument("--header-offset", type=lambda s: int(s, 0), default=PLACEHOLDER_OFF,
                    help="bundle 头部偏移占位符位置（默认 0x24F38，PCL CE 2.15.1 x64）")
    args = ap.parse_args()

    src = args.input
    dst = args.output or (os.path.splitext(src)[0] + ".patched.exe")
    with open(src, "rb") as f:
        data = f.read()

    if len(data) <= args.header_offset + 8:
        raise SystemExit("文件太小，不是有效的 PCL CE 单文件包")
    header_off = struct.unpack_from("<q", data, args.header_offset)[0]
    if not (0 < header_off < len(data)):
        raise SystemExit("bundle 头部偏移无效 (0x%X)，请确认输入是 PCL CE 2.15.1 x64 原版 exe，"
                         "或用 --header-offset 指定正确位置" % header_off)

    entries, info = parse_bundle(data, header_off)
    print("bundle: %s, %d 个条目, header@0x%X" % (info["bundle_id"], info["count"], header_off))

    targets = ["Plain Craft Launcher 2.dll", "PCL.Core.dll"]
    for name in targets:
        if name not in entries:
            raise SystemExit("bundle 中缺少 %s" % name)
        if entries[name]["csize"] != 0:
            raise SystemExit("%s 是压缩存储的，当前脚本仅支持未压缩条目" % name)

    out = bytearray(data)
    for name, patcher in [("Plain Craft Launcher 2.dll", patch_main_dll), ("PCL.Core.dll", patch_core_dll)]:
        e = entries[name]
        blob = bytes(data[e["offset"]:e["offset"] + e["size"]])
        new_blob = patcher(blob)
        if len(new_blob) != e["size"]:
            raise SystemExit("%s 补丁后大小变化，不支持" % name)
        out[e["offset"]:e["offset"] + e["size"]] = new_blob

    with open(dst, "wb") as f:
        f.write(out)
    print("完成 -> %s (%d 字节)" % (dst, len(out)))


if __name__ == "__main__":
    main()
