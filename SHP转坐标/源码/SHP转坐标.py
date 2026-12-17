# -*- coding: gbk -*-
"""
SHP 转坐标 TXT 导出工具  v2.0
用途：读取 CGCS2000 高斯 3 度带 shp，按“补充耕地地块坐标”txt 格式导出。
说明：无第三方依赖，仅用标准库 + tkinter。
"""
import os
import re
import sys
import math
import struct
import datetime
import traceback
import configparser
from decimal import Decimal, ROUND_HALF_UP
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

APP_TITLE = "SHP转坐标  v2.0"
INI_NAME = "字段映射.ini"

# 点号规则
RULE_DEFAULT = "默认规则"                      # 闭合点回本环首点号
RULE_CONT = "连续编号（闭合点用顺序号）"        # 每行都给新号

# 输出字段 -> 中文名（默认映射名与键同名）
FIELD_CN = {
    "TBBH": "图斑编号",
    "TBMC": "图斑名称",
    "TBMJ": "图斑面积",
    "SJNF": "补充耕地实施年份",
    "PDJB": "耕地坡度级别",
    "DLYT": "地块用途",
    "DLMC": "地类",
    "GDZL": "耕地质量等级",
    "BZ": "备注",
}
REQUIRED = ["TBBH", "TBMJ", "SJNF", "DLYT", "DLMC", "GDZL"]
DEFAULT_MAP = {k: k for k in FIELD_CN}

SETTINGS_NAME = "设置.ini"
_SETTINGS_CACHE = {}


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def settings_path():
    """优先放 exe 同目录；目录不可写时退到 %APPDATA%\\SHP转坐标\\"""
    if "p" in _SETTINGS_CACHE:
        return _SETTINGS_CACHE["p"]
    d = app_dir()
    p = os.path.join(d, SETTINGS_NAME)
    try:
        probe = os.path.join(d, ".~write_test.tmp")
        f = open(probe, "wb")
        f.write(b"1")
        f.close()
        os.remove(probe)
    except Exception:
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        d2 = os.path.join(base, "SHP转坐标")
        try:
            if not os.path.isdir(d2):
                os.makedirs(d2)
        except Exception:
            pass
        p = os.path.join(d2, SETTINGS_NAME)
    _SETTINGS_CACHE["p"] = p
    return p


def load_settings():
    cfg = {"point_rule": RULE_DEFAULT, "label_fields": [], "remember": False}
    p = settings_path()
    if not os.path.isfile(p):
        return cfg
    cp = None
    for enc in ("gbk", "utf-8"):
        try:
            c = configparser.ConfigParser()
            c.read(p, encoding=enc)
            cp = c
            break
        except Exception:
            cp = None
            continue
    if cp is None:
        return cfg
    # 老版本写的 ini 没有“记住选择”这一项，按“记忆”处理，免得白记
    try:
        cfg["remember"] = (cp.get("常规", "记住选择").strip() not in ("0", "否", "false", "False"))
    except Exception:
        cfg["remember"] = True
    if not cfg["remember"]:
        return cfg
    try:
        v = cp.get("常规", "点号规则").strip()
        if v in (RULE_DEFAULT, RULE_CONT):
            cfg["point_rule"] = v
    except Exception:
        pass
    try:
        lf = cp.get("常规", "标注字段").strip()
        if lf:
            cfg["label_fields"] = [x.strip() for x in lf.split(",") if x.strip()]
    except Exception:
        pass
    return cfg


def save_settings(cfg):
    p = settings_path()
    cp = configparser.ConfigParser()
    cp.add_section("常规")
    cp.set("常规", "记住选择", "1" if cfg.get("remember") else "0")
    cp.set("常规", "点号规则", cfg.get("point_rule") or RULE_DEFAULT)
    lf = cfg.get("label_fields") or []
    cp.set("常规", "标注字段", ",".join(lf))
    try:
        with open(p, "w", encoding="gbk") as f:
            cp.write(f)
        return True
    except Exception:
        return False


def drop_settings():
    """关掉“记住选择”时把 ini 删掉，程序目录不留垃圾文件"""
    removed = False
    paths = [settings_path()]
    for extra in (os.path.join(app_dir(), SETTINGS_NAME),
                  os.path.join(os.environ.get("APPDATA") or "", "SHP转坐标", SETTINGS_NAME)):
        if extra and extra not in paths:
            paths.append(extra)
    for p in paths:
        try:
            if p and os.path.isfile(p):
                os.remove(p)
                removed = True
        except Exception:
            pass
    return removed

# CGCS2000 椭球
A_CGCS2000 = 6378137.0
F_CGCS2000 = 1 / 298.257222101
E2_CGCS2000 = 2 * F_CGCS2000 - F_CGCS2000 * F_CGCS2000


# ============================ 数值格式化 ============================
def fmt(v, nd):
    """四舍五入（ROUND_HALF_UP），保留 nd 位小数。"""
    try:
        d = Decimal(repr(float(v))).quantize(Decimal(1).scaleb(-nd), rounding=ROUND_HALF_UP)
    except Exception:
        return str(v)
    return format(d, "f")


def trim_num(s):
    """数值文本去尾零：3.00 -> 3，2.96 -> 2.96，0.3272 -> 0.3272"""
    if s is None:
        return ""
    t = str(s).strip()
    if not t:
        return ""
    try:
        float(t)
    except Exception:
        return t
    if "." in t:
        t = t.rstrip("0").rstrip(".")
    return t or "0"


def to_num(s):
    """dbf/txt 里的数值文本 -> float。科学计数法（4.28000e+00）、前后空格、千分位都能认；
    不是数值则返回 None。"""
    if s is None:
        return None
    t = str(s).strip().replace(",", "").replace("，", "")
    if not t:
        return None
    try:
        return float(t)
    except Exception:
        return None


def num_n(s, nd):
    """按列精度输出数值：整数原样（3）、非整数保留 nd 位小数（4.28）；
    科学计数法先转普通数值。空值/非数值原样返回。"""
    v = to_num(s)
    if v is None:
        return str(s if s is not None else "").strip()
    if abs(v - round(v)) < 1e-9:
        return "%d" % int(round(v))
    return fmt(v, nd)


# ============================ SHP 读取 ============================
def read_shp(path):
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 100:
        raise ValueError("shp 文件不完整")
    file_code = struct.unpack(">i", data[0:4])[0]
    if file_code != 9994:
        raise ValueError("不是标准的 shp 文件（文件头标识错误）")
    shape_type = struct.unpack("<i", data[32:36])[0]
    if shape_type in (31,):
        raise ValueError("不支持 MultiPatch 类型")
    if shape_type not in (5, 15, 25):
        raise ValueError("仅支持面要素（Polygon / PolygonZ / PolygonM），当前类型码为 %d" % shape_type)

    records = []
    pos = 100
    n = len(data)
    while pos + 8 <= n:
        _num, clen = struct.unpack(">ii", data[pos:pos + 8])
        content = data[pos + 8: pos + 8 + clen * 2]
        pos += 8 + clen * 2
        if len(content) < 4:
            continue
        st = struct.unpack("<i", content[0:4])[0]
        if st == 0:
            records.append(([], []))
            continue
        if st not in (5, 15, 25):
            records.append(([], []))
            continue
        nparts, npoints = struct.unpack("<ii", content[36:44])
        parts = list(struct.unpack("<%di" % nparts, content[44:44 + 4 * nparts]))
        off = 44 + 4 * nparts
        pts = []
        for i in range(npoints):
            x, y = struct.unpack("<dd", content[off + 16 * i: off + 16 * i + 16])
            pts.append((x, y))
        parts.append(npoints)
        rings = []
        for i in range(nparts):
            ring = pts[parts[i]:parts[i + 1]]
            if ring:
                rings.append(ring)
        records.append((parts, rings))
    return shape_type, records


# ============================ DBF 读取 ============================
def read_dbf(path):
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 32:
        raise ValueError("dbf 文件不完整")
    nrec = struct.unpack("<i", data[4:8])[0]
    hdr_len = struct.unpack("<H", data[8:10])[0]
    rec_len = struct.unpack("<H", data[10:12])[0]

    fields = []
    i = 32
    while i + 32 <= hdr_len:
        if data[i] == 0x0D:
            break
        raw_name = data[i:i + 11].split(b"\x00")[0]
        try:
            name = raw_name.decode("gbk").strip()
        except Exception:
            name = raw_name.decode("latin-1").strip()
        ftype = chr(data[i + 11])
        flen = data[i + 16]
        fdec = data[i + 17]
        fields.append((name, ftype, flen, fdec))
        i += 32

    enc_list = ["gbk", "utf-8", "latin-1"]
    recs = []
    for r in range(nrec):
        start = hdr_len + r * rec_len
        block = data[start:start + rec_len]
        if len(block) < rec_len:
            break
        if block[0:1] == b"*":
            continue
        row = {}
        off = 1
        for (name, ftype, flen, fdec) in fields:
            raw = block[off:off + flen]
            off += flen
            val = None
            for enc in enc_list:
                try:
                    val = raw.decode(enc).strip().strip("\x00").strip()
                    break
                except Exception:
                    continue
            row[name] = val if val is not None else ""
        recs.append(row)
    return fields, recs


# ============================ PRJ 解析 ============================
def parse_prj(text):
    up = text.upper()
    info = {
        "raw": text,
        "is_projected": "PROJCS" in up,
        "is_cgcs2000": ("CHINA_2000" in up) or ("CGCS2000" in up) or ("CGCS_2000" in up),
        "cm": None,
        "fe": None,
        "zone": None,
        "has_prefix": False,
        "degree3": ("3_DEGREE" in up) or ("3_DEGREES" in up),
        "name": "",
    }
    m = re.search(r'PROJCS\s*\[\s*"([^"]+)"', text, re.I)
    if m:
        info["name"] = m.group(1)
    m = re.search(r'Central_Meridian"?\s*,\s*(-?[\d\.]+)', text, re.I)
    if m:
        info["cm"] = float(m.group(1))
    m = re.search(r'False_Easting"?\s*,\s*(-?[\d\.]+)', text, re.I)
    if m:
        info["fe"] = float(m.group(1))

    if info["cm"] is not None and info["cm"] != 0:
        z = info["cm"] / 3.0
        if abs(z - round(z)) < 1e-6:
            info["zone"] = int(round(z))
    if info["fe"] is not None and abs(info["fe"]) >= 1e6:
        info["zone"] = int(abs(info["fe"]) // 1e6)
        info["has_prefix"] = True
    return info


# ============================ 高斯投影正算 ============================
def _meridian_arc(lat, a, e2):
    e4 = e2 * e2
    e6 = e4 * e2
    return a * ((1 - e2 / 4 - 3 * e4 / 64 - 5 * e6 / 256) * lat
                - (3 * e2 / 8 + 3 * e4 / 32 + 45 * e6 / 1024) * math.sin(2 * lat)
                + (15 * e4 / 256 + 45 * e6 / 1024) * math.sin(4 * lat)
                - (35 * e6 / 3072) * math.sin(6 * lat))


def gk_forward(lat_deg, lon_deg, zone, a=A_CGCS2000, e2=E2_CGCS2000, k=1.0):
    """CGCS2000 高斯 3 度带正算，返回 (东坐标含带号前缀, 北坐标)"""
    lat = math.radians(lat_deg)
    l0 = math.radians(zone * 3.0)
    l = math.radians(lon_deg) - l0
    e12 = e2 / (1 - e2)
    N = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    t = math.tan(lat)
    eta2 = e12 * math.cos(lat) ** 2
    X = _meridian_arc(lat, a, e2)
    cl = math.cos(lat)
    x = X + N * t * cl ** 2 * l ** 2 / 2 \
        + N * t * cl ** 4 * (5 - t ** 2 + 9 * eta2 + 4 * eta2 ** 2) * l ** 4 / 24 \
        + N * t * cl ** 6 * (61 - 58 * t ** 2 + t ** 4) * l ** 6 / 720
    y = N * cl * l \
        + N * cl ** 3 * (1 - t ** 2 + eta2) * l ** 3 / 6 \
        + N * cl ** 5 * (5 - 18 * t ** 2 + t ** 4 + 14 * eta2 - 58 * eta2 * t ** 2) * l ** 5 / 120
    y = y * k + zone * 1000000 + 500000
    x = x * k
    return y, x


# ============================ 几何工具 ============================
def signed_area(ring):
    """(东,北) 坐标，逆时针为正，顺时针为负"""
    s = 0.0
    n = len(ring)
    for i in range(n - 1):
        x1, y1 = ring[i]
        x2, y2 = ring[i + 1]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def point_in_ring(pt, ring):
    x, y = pt
    inside = False
    n = len(ring)
    for i in range(n - 1):
        x1, y1 = ring[i]
        x2, y2 = ring[i + 1]
        if (y1 > y) != (y2 > y):
            xin = (x2 - x1) * (y - y1) / (y2 - y1 + 1e-18) + x1
            if x < xin:
                inside = not inside
    return inside


def _orient(a, b, c):
    v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    if abs(v) < 1e-12:
        return 0
    return 1 if v > 0 else -1


def _on_seg(a, b, c):
    return min(a[0], b[0]) - 1e-12 <= c[0] <= max(a[0], b[0]) + 1e-12 and \
           min(a[1], b[1]) - 1e-12 <= c[1] <= max(a[1], b[1]) + 1e-12


def _seg_cross(p1, p2, p3, p4):
    d1 = _orient(p3, p4, p1)
    d2 = _orient(p3, p4, p2)
    d3 = _orient(p1, p2, p3)
    d4 = _orient(p1, p2, p4)
    if d1 != d2 and d3 != d4:
        return True
    if d1 == 0 and _on_seg(p3, p4, p1):
        return True
    if d2 == 0 and _on_seg(p3, p4, p2):
        return True
    if d3 == 0 and _on_seg(p1, p2, p3):
        return True
    if d4 == 0 and _on_seg(p1, p2, p4):
        return True
    return False


def self_intersect(ring):
    n = len(ring) - 1
    if n < 4:
        return False
    if n > 3000:
        return False
    for i in range(n):
        p1, p2 = ring[i], ring[i + 1]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            if j == i + 1:
                continue
            p3, p4 = ring[j], ring[j + 1]
            if _seg_cross(p1, p2, p3, p4):
                return True
    return False


def close_ring(ring):
    if len(ring) >= 2 and ring[0] != ring[-1]:
        return list(ring) + [ring[0]]
    return list(ring)


def reverse_keep_start(ring):
    if len(ring) < 2:
        return list(ring)
    if ring[0] == ring[-1]:
        return [ring[0]] + list(reversed(ring[1:-1])) + [ring[0]]
    return [ring[0]] + list(reversed(ring[1:]))


# ============================ 转换核心 ============================
class ConvertResult(object):
    def __init__(self):
        self.ok = False
        self.errors = []          # 阻断级
        self.warnings = []        # 警告级
        self.area_confirm = []    # 面积差超限（需确认）
        self.out_path = ""
        self.renamed = False
        self.count = 0
        self.header = []


def load_mapping(ini_path):
    mapping = dict(DEFAULT_MAP)
    used_ini = None
    for p in [ini_path]:
        if p and os.path.isfile(p):
            cp = configparser.ConfigParser()
            try:
                cp.read(p, encoding="gbk")
            except Exception:
                try:
                    cp.read(p, encoding="utf-8")
                except Exception:
                    continue
            sec = None
            for s in cp.sections():
                if s.strip() in ("字段映射", "映射", "MAPPING"):
                    sec = s
                    break
            if sec is None and cp.sections():
                sec = cp.sections()[0]
            if sec:
                for k in FIELD_CN:
                    if cp.has_option(sec, k):
                        v = cp.get(sec, k).strip()
                        if v:
                            mapping[k] = v
            used_ini = p
    return mapping, used_ini


def convert(shp_path, opts, force_area=False):
    """opts: 带号(int/None), 单位, 日期"""
    res = ConvertResult()
    base = os.path.splitext(shp_path)[0]
    dbf_path = base + ".dbf"
    prj_path = base + ".prj"

    # --- 坐标系 ---
    proj = None
    if not os.path.isfile(prj_path):
        res.errors.append("缺少 .prj 投影文件，无法确认坐标系（请先定义投影）")
    else:
        with open(prj_path, "r", encoding="utf-8", errors="ignore") as f:
            prj_text = f.read()
        proj = parse_prj(prj_text)
        if not proj["is_cgcs2000"]:
            res.errors.append("坐标系不是 2000 国家大地坐标系（.prj 为：%s），已停止。" %
                              (proj["name"] or "未知"))
    if res.errors:
        return res

    # --- 属性表 ---
    if not os.path.isfile(dbf_path):
        res.errors.append("缺少 .dbf 属性文件")
        return res
    dbf_fields, rows = read_dbf(dbf_path)
    dbf_names = [f[0] for f in dbf_fields]

    mapping, used_ini = load_mapping(opts.get("ini_path") or
                                     os.path.join(os.path.dirname(os.path.abspath(shp_path)), INI_NAME))
    res.used_ini = used_ini

    # 字段列缺失：只警告、不拦，对应列留空输出（值存在但为空仍按必填拦截）
    miss_map = [k for k in FIELD_CN if (mapping.get(k) or k) not in dbf_names]
    if "PDJB" in miss_map:
        res.warnings.append("dbf 中没有坡度级别字段（%s），坡度全部按 1 处理、该列照常输出"
                            % mapping.get("PDJB"))
        miss_map = [k for k in miss_map if k != "PDJB"]
    if "TBMC" in miss_map:
        # 名称列属可选项：老数据没有这一列时，地块名称自动按“地块N”生成，不提示
        miss_map = [k for k in miss_map if k != "TBMC"]
    if miss_map:
        res.warnings.append("dbf 中找不到字段：%s，对应列将留空输出（字段名不同请在 %s 里配映射）"
                            % ("、".join("%s(%s)" % (k, mapping.get(k) or k) for k in miss_map),
                               INI_NAME))

    # --- 图形 ---
    shape_type, records = read_shp(shp_path)
    if not records:
        res.errors.append("shp 中没有任何面要素")
        return res
    if len(records) != len(rows):
        res.warnings.append("shp 要素数(%d) 与 dbf 记录数(%d) 不一致，按较小值处理" %
                            (len(records), len(rows)))

    # --- 带号 ---
    ui_zone = opts.get("zone")
    prj_zone = proj.get("zone")
    geom_zone = None
    geo_lon = None
    for _parts, _rings in records:
        for _r in _rings:
            for _p in _r:
                if proj["is_projected"] and abs(_p[0]) >= 1e6:
                    geom_zone = int(abs(_p[0]) // 1e6)
                    break
                if not proj["is_projected"] and geo_lon is None:
                    geo_lon = _p[0]
            if geom_zone:
                break
        if geom_zone:
            break

    if not proj["is_projected"]:
        # 经纬度数据：按经度推算 3 度带
        auto_geo = None
        if geo_lon is not None and 73.0 <= geo_lon <= 135.0:
            auto_geo = int(geo_lon / 3.0) + 1
        zone = ui_zone or auto_geo
        if ui_zone and auto_geo and ui_zone != auto_geo:
            res.warnings.append("界面指定带号 %d 与经度推算的 %d 带不一致，已按界面带号投影输出" %
                                (ui_zone, auto_geo))
    else:
        zone = ui_zone or geom_zone or prj_zone
        if ui_zone and geom_zone and ui_zone != geom_zone:
            res.warnings.append("界面指定带号 %d 与坐标前缀 %d 带不一致，X 前缀已按 %d 带重写" %
                                (ui_zone, geom_zone, ui_zone))
        elif geom_zone and prj_zone and geom_zone != prj_zone:
            res.warnings.append(".prj 声明 %d 带，但坐标实为 %d 带，已按坐标的 %d 带输出" %
                                (prj_zone, geom_zone, geom_zone))
        elif ui_zone and prj_zone and ui_zone != prj_zone:
            res.warnings.append("界面指定带号 %d 与 .prj 的 %d 带不一致，已按界面带号输出" %
                                (ui_zone, prj_zone))

    if zone is None:
        res.errors.append("无法自动识别带号，请在界面填写带号后重试")
        return res

    # --- 逐要素 ---
    body = []
    n_feat = min(len(records), len(rows))
    for idx in range(n_feat):
        parts, rings = records[idx]
        row = rows[idx]
        label = (row.get(mapping.get("TBBH", "TBBH"), "") or "").strip() or ("第%d个要素" % (idx + 1))

        # 属性
        vals = {}
        for k in FIELD_CN:
            fname = mapping.get(k) or k
            vals[k] = (row.get(fname, "") or "").strip()

        # 必填（缺列已在上面警告，这里只管“有列但值为空”）
        for k in REQUIRED:
            if k in miss_map:
                continue
            if vals[k] == "":
                res.errors.append("%s：必填字段【%s(%s)】为空" % (label, FIELD_CN[k], k))
        if vals["PDJB"] == "":
            vals["PDJB"] = "1"
            res.warnings.append("%s：坡度级别为空，已按 1 处理" % label)
        else:
            try:
                pj = int(float(vals["PDJB"]))
                if pj < 1 or pj > 5:
                    res.errors.append("%s：坡度级别=%s，不在 1~5 之间" % (label, vals["PDJB"]))
            except Exception:
                res.errors.append("%s：坡度级别=%s 不是数字" % (label, vals["PDJB"]))

        # 图斑编号位数（警告项）
        tb = vals["TBBH"]
        if tb and len(tb) != 21:
            res.warnings.append("%s：图斑编号长度 %d 位，不是规范 21 位" % (label, len(tb)))
        elif tb and not re.match(r"^[A-Za-z]\d{20}$", tb):
            res.warnings.append("%s：图斑编号格式异常（应为 1 位字母 + 20 位数字）" % label)

        # 地类（警告项）
        if vals["DLMC"] and vals["DLMC"] not in ("水田", "水浇地", "旱地"):
            res.warnings.append("%s：地类为“%s”，不是水田/水浇地/旱地" % (label, vals["DLMC"]))

        # 面积小数位（警告项）：按数值判断，科学计数法、尾随零不算超位
        if "TBMJ" not in miss_map:
            _mj = to_num(vals["TBMJ"])
            if _mj is not None and abs(round(_mj, 4) - _mj) > 5e-7:
                res.warnings.append("%s：图斑面积 %s 小数位超过 4 位，已按 4 位输出"
                                    % (label, vals["TBMJ"]))

        # 几何
        if not rings:
            res.errors.append("%s：图形为空（Null Shape）" % label)
            continue
        if len(rings) < 1:
            continue

        # 投影转换
        def to_xy(pt):
            x, y = pt
            if not proj["is_projected"]:
                zg = zone
                if x >= 1e6:
                    x = x % 1e6
                return gk_forward(y, x, zg)
            if x >= 1e6 and ui_zone and int(x // 1e6) != ui_zone:
                x = x % 1e6 + ui_zone * 1e6
            elif x < 1e6:
                x = x + zone * 1e6
            return x, y

        # 环处理
        norm_rings = []
        for r in rings:
            r2 = close_ring([to_xy(p) for p in r])
            if len(r2) < 4:
                res.errors.append("%s：存在顶点少于 3 个的环" % label)
                continue
            if self_intersect(r2):
                res.errors.append("%s：存在自相交的环" % label)
                continue
            norm_rings.append(r2)
        if not norm_rings:
            continue

        # 环拓扑判定：以“包含关系”为主，方向为辅
        n_r = len(norm_rings)
        a_abs = [abs(signed_area(r)) for r in norm_rings]
        parent = [-1] * n_r
        for i in range(n_r):
            best = -1
            for j in range(n_r):
                if i == j or a_abs[j] <= a_abs[i]:
                    continue
                if point_in_ring(norm_rings[i][0], norm_rings[j]):
                    if best == -1 or a_abs[j] < a_abs[best]:
                        best = j
            parent[i] = best

        outers = [i for i in range(n_r) if parent[i] == -1]
        if len(outers) > 1:
            res.errors.append("%s：外环 %d 个，属多部件图斑，暂不支持（请在 ArcGIS 中按部件拆分后再导）" %
                              (label, len(outers)))
            continue
        if not outers:
            res.errors.append("%s：环的包含关系无法判定（无最外层环）" % label)
            continue

        depth = [0] * n_r
        for i in range(n_r):
            d = 0
            k = parent[i]
            while k != -1:
                d += 1
                k = parent[k]
            depth[i] = d
        if max(depth) > 1:
            res.errors.append("%s：存在洞中岛（嵌套超过 2 层），暂不支持" % label)
            continue

        # 方向与包含关系一致性（不一致则规整并给警告）
        for i in range(n_r):
            want_cw = (depth[i] % 2 == 0)     # 外环顺时针、洞逆时针
            if (signed_area(norm_rings[i]) < 0) != want_cw:
                res.warnings.append("%s：环方向与包含关系不一致，已按“外环顺时针/洞逆时针”规整" % label)

        oi = outers[0]
        outer = norm_rings[oi]
        if signed_area(outer) > 0:
            outer = reverse_keep_start(outer)
        holes = []
        for i in range(n_r):
            if i == oi or depth[i] != 1:
                continue
            h = norm_rings[i]
            if signed_area(h) < 0:
                h = reverse_keep_start(h)
            holes.append(h)

        # 净面积
        geo = abs(signed_area(outer))
        for h in holes:
            geo -= abs(signed_area(h))
        geo_ha = geo / 10000.0

        mj = None
        if "TBMJ" not in miss_map:
            try:
                mj = float(vals["TBMJ"])
            except Exception:
                res.errors.append("%s：图斑面积 %s 不是数字" % (label, vals["TBMJ"]))
                continue

            if mj > 0:
                diff = abs(mj - geo_ha) / mj * 100.0
                if diff > 1.0:
                    res.area_confirm.append((label, mj, round(geo_ha, 4), round(diff, 2)))

        # 重复点/极短边（警告）
        short = 0
        for r in [outer] + holes:
            for i in range(len(r) - 1):
                dx = r[i + 1][0] - r[i][0]
                dy = r[i + 1][1] - r[i][1]
                if math.hypot(dx, dy) < 0.001:
                    short += 1
        if short:
            res.warnings.append("%s：存在 %d 处间距小于 0.001 米的重复点/极短边" % (label, short))

        # 组装坐标行
        total = len(outer) + sum(len(h) for h in holes)
        if total > 999:
            res.warnings.append("%s：点数 %d 超过 999，点号将变成 4 位" % (label, total))

        lines = []
        rule = opts.get("point_rule") or RULE_DEFAULT
        if rule == RULE_DEFAULT:
            # 默认规则：点号跨环连续递增，但每环最后一行（闭合点）用本环首点的编号
            seq = 0
            for pi, r in enumerate([outer] + holes, start=1):
                closed = len(r) >= 2 and r[0] == r[-1]
                first_no = seq + 1
                for k in range(len(r)):
                    p = r[k]
                    if closed and k == len(r) - 1:
                        num = first_no
                    else:
                        seq += 1
                        num = seq
                    lines.append("J%03d,%d,%s,%s" % (num, pi, fmt(p[1], 3), fmt(p[0], 3)))
        else:
            seq = 0
            for pi, r in enumerate([outer] + holes, start=1):
                for p in r:
                    seq += 1
                    lines.append("J%03d,%d,%s,%s" % (seq, pi, fmt(p[1], 3), fmt(p[0], 3)))

        # 第 4 列“地块名称”：优先取 dbf 的图斑名称（TBMC），为空时按“地块N”自动生成
        mc = (vals.get("TBMC") or "").strip().replace(",", "，").replace("@", "＠")
        if not mc:
            mc = "地块%d" % (idx + 1)

        head = "%d,%s,%s,%s,%s,%s,面,,%s,%s,%s,%s,@" % (
            total, ("" if mj is None else fmt(mj, 4)), tb, mc, vals["SJNF"],
            num_n(vals["PDJB"], 0), vals["DLYT"], vals["BZ"].replace(",", "，"),
            vals["DLMC"], num_n(vals["GDZL"], 2))
        body.append(head)
        body.extend(lines)

    if res.errors:
        return res

    if res.area_confirm and not force_area:
        res.ok = False
        res.count = n_feat
        return res

    # --- 文件头 ---
    header = [
        "[属性描述]",
        "格式版本号=",
        "数据产生单位=%s" % opts.get("unit", ""),
        "数据产生日期=%s" % opts.get("date", ""),
        "坐标系=2000国家大地坐标系",
        "几度分带=3",
        "投影类型=高斯克吕格",
        "计量单位=米",
        "带号=%d" % zone,
        "精度=0.001",
        "转换参数=0,0,0,0,0,0,0",
        "[地块坐标]",
    ]
    res.header = header

    # --- 写文件 ---
    out_dir = opts.get("out_dir") or os.path.dirname(os.path.abspath(shp_path))
    out_name = opts.get("out_name") or (os.path.splitext(os.path.basename(shp_path))[0] + ".txt")
    if not out_name.lower().endswith(".txt"):
        out_name += ".txt"
    out_path = os.path.join(out_dir, out_name)
    final_path = out_path
    if os.path.exists(final_path):
        stem, ext = os.path.splitext(out_path)
        k = 1
        while os.path.exists("%s_%d%s" % (stem, k, ext)):
            k += 1
        final_path = "%s_%d%s" % (stem, k, ext)
        res.renamed = True

    tmp_path = final_path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="gbk", newline="") as f:
            f.write("\r\n".join(header + body) + "\r\n")
        os.replace(tmp_path, final_path)
    except Exception as e:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        res.errors.append("写文件失败：%s" % e)
        return res

    res.ok = True
    res.out_path = final_path
    res.count = n_feat
    return res


# ============================ TXT → SHP ============================
def wkt_gk(zone, degree=3):
    fe = 500000.0 + zone * 1000000
    cm = zone * degree
    return ('PROJCS["CGCS2000_3_Degree_GK_Zone_%d",GEOGCS["GCS_China_Geodetic_Coordinate_System_2000",'
            'DATUM["D_China_2000",SPHEROID["CGCS2000",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],'
            'UNIT["Degree",0.0174532925199433]],PROJECTION["Gauss_Kruger"],'
            'PARAMETER["False_Easting",%.1f],PARAMETER["False_Northing",0.0],'
            'PARAMETER["Central_Meridian",%.1f],PARAMETER["Scale_Factor",1.0],'
            'PARAMETER["Latitude_Of_Origin",0.0],UNIT["Meter",1.0]]' % (zone, fe, cm))


TXT_FIELDS = [("TBBH", "C", 21, 0), ("TBMC", "C", 50, 0), ("TBMJ", "N", 19, 4), ("SJNF", "C", 4, 0),
              ("PDJB", "N", 1, 0), ("DLYT", "C", 20, 0), ("DLMC", "C", 10, 0),
              ("GDZL", "N", 5, 2), ("BZ", "C", 50, 0)]


def parse_coord_txt(path, warns=None):
    """解析坐标 txt，返回 (表头字典, 地块列表)；表头列数不足只记警告，缺的字段按空处理"""
    raw = open(path, "rb").read()
    text = None
    for enc in ("utf-8", "gbk", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except Exception:
            continue
    if text is None:
        raise ValueError("文件编码无法识别，请另存为 ANSI 或 UTF-8 后重试")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    header = {}
    feats = []
    cur = None
    in_body = False
    in_note = False
    short_rows = 0
    short_sample = None
    for line in text.split("\n"):
        s = line.strip().strip("\ufeff").strip()
        if in_note:
            if "】" in s:
                in_note = False
            continue
        if not s:
            continue
        if s.startswith("["):
            in_body = ("地块坐标" in s)
            continue
        if not in_body:
            if "=" in s:
                k, v = s.split("=", 1)
                header[k.strip()] = v.strip()
            continue
        if s.startswith("【"):
            if "】" not in s:
                in_note = True
            continue
        parts = s.split(",")
        if parts[0].strip().upper().startswith("J") and len(parts) >= 4:
            try:
                seq = int(parts[1])
                y = float(parts[2])
                x = float(parts[3])
            except Exception:
                raise ValueError("坐标行无法解析：%s" % s)
            if cur is None:
                raise ValueError("坐标行出现在表头之前：%s" % s)
            cur["_pts"].append((seq, (x, y)))
            continue
        if len(parts) < 12:
            # 列数不足：不拦，缺的列按空值处理（只在末尾汇总一条警告）
            short_rows += 1
            if short_rows == 1:
                short_sample = (len(parts), s)
            parts = list(parts) + [""] * (12 - len(parts))
        cur = {
            "npts": parts[0].strip(), "TBMJ": parts[1].strip(), "TBBH": parts[2].strip(),
            "TBMC": parts[3].strip(), "name": parts[3].strip(),
            "SJNF": parts[4].strip(), "PDJB": parts[5].strip(),
            "geom": parts[6].strip(), "_pts": [],
            "DLYT": parts[8].strip(), "BZ": parts[9].strip(),
            "DLMC": parts[10].strip(), "GDZL": parts[11].strip(),
        }
        feats.append(cur)

    if short_rows and warns is not None:
        warns.append("%d 个表头行字段不足 12 列（例：只有 %d 列），缺的字段已按空值写入 shp：%s" %
                     (short_rows, short_sample[0], short_sample[1][:60]))

    for f in feats:
        groups = []
        seen = {}
        for seq, pt in f["_pts"]:
            if seq not in seen:
                seen[seq] = []
                groups.append((seq, seen[seq]))
            seen[seq].append(pt)
        f["rings"] = [g[1] for g in groups]
        f["seqs"] = [g[0] for g in groups]
        del f["_pts"]
    return header, feats


def write_shapefile(base, feats, zone):
    """生成 shp/shx/dbf/prj；feats: [{rings:[[(x,y)...]], TBBH,...}]"""
    rec_blocks = []
    gminx = gminy = gmaxx = gmaxy = 0.0
    first = True
    for f in feats:
        parts, pts = [], []
        for r in f["rings"]:
            parts.append(len(pts))
            pts.extend(r)
        bx = [p[0] for p in pts]
        by = [p[1] for p in pts]
        box = (min(bx), min(by), max(bx), max(by))
        if first:
            gminx, gminy, gmaxx, gmaxy = box
            first = False
        else:
            gminx = min(gminx, box[0]); gminy = min(gminy, box[1])
            gmaxx = max(gmaxx, box[2]); gmaxy = max(gmaxy, box[3])
        content = struct.pack("<i", 5)
        content += struct.pack("<4d", *box)
        content += struct.pack("<ii", len(parts), len(pts))
        content += struct.pack("<%di" % len(parts), *parts)
        for (x, y) in pts:
            content += struct.pack("<dd", x, y)
        rec_blocks.append(content)

    def head(total_words):
        h = struct.pack(">i", 9994) + b"\x00" * 20 + struct.pack(">i", total_words)
        h += struct.pack("<ii", 1000, 5)
        h += struct.pack("<4d", gminx, gminy, gmaxx, gmaxy)
        h += struct.pack("<4d", 0, 0, 0, 0)
        return h

    body = b""
    for i, cb in enumerate(rec_blocks):
        body += struct.pack(">ii", i + 1, len(cb) // 2) + cb
    open(base + ".shp", "wb").write(head((100 + len(body)) // 2) + body)

    body2 = b""
    off = 100
    for i, cb in enumerate(rec_blocks):
        body2 += struct.pack(">ii", off // 2, len(cb) // 2)
        off += 8 + len(cb)
    open(base + ".shx", "wb").write(head((100 + len(body2)) // 2) + body2)

    nd = datetime.date.today()
    total = 1 + sum(f[2] for f in TXT_FIELDS)
    dbf = struct.pack("<4B", 0x03, nd.year - 1900, nd.month, nd.day)
    dbf += struct.pack("<i", len(feats)) + struct.pack("<HH", 32 + 32 * len(TXT_FIELDS) + 1, total)
    dbf += b"\x00" * 20
    for (name, ftype, flen, fdec) in TXT_FIELDS:
        dbf += name.encode("gbk")[:10].ljust(11, b"\x00") + ftype.encode("ascii") \
            + b"\x00" * 4 + struct.pack("<BB", flen, fdec) + b"\x00" * 14
    dbf += b"\x0d"
    for f in feats:
        dbf += b" "
        for (name, ftype, flen, fdec) in TXT_FIELDS:
            v = str(f.get(name, "") or "")
            b = v.encode("gbk", "replace")[:flen]
            dbf += b.rjust(flen, b" ") if ftype in ("N", "F") else b.ljust(flen, b" ")
    open(base + ".dbf", "wb").write(dbf + b"\x1a")

    open(base + ".prj", "w", encoding="utf-8").write(wkt_gk(zone))


def txt2shp(txt_path, opts):
    """坐标 txt 还原成模板 shp"""
    res = ConvertResult()
    try:
        header, feats = parse_coord_txt(txt_path, res.warnings)
    except Exception as e:
        res.errors.append("解析失败：%s" % e)
        return res
    if not feats:
        res.errors.append("没有解析到任何地块（[地块坐标] 之后没有表头行）")
        return res

    # 带号：界面 > 坐标前缀 > 表头
    head_zone = 0
    try:
        head_zone = int(float(header.get("带号", "") or 0))
    except Exception:
        head_zone = 0
    prefix_zone = 0
    xs = []
    for f in feats:
        for r in f["rings"]:
            for p in r:
                if abs(p[0]) >= 1e6:
                    xs.append(int(abs(p[0]) // 1e6))
    if xs:
        prefix_zone = max(set(xs), key=xs.count)

    zone = opts.get("zone") or prefix_zone or head_zone
    if not opts.get("zone"):
        if prefix_zone and head_zone and prefix_zone != head_zone:
            res.warnings.append("txt 表头带号 %d 与坐标前缀 %d 带不一致，已按坐标的 %d 带生成 .prj" %
                                (head_zone, prefix_zone, prefix_zone))
        elif prefix_zone and not head_zone:
            res.warnings.append("表头没有带号，已按坐标前缀推为 %d 带" % prefix_zone)
    if not zone or zone < 1 or zone > 60:
        res.errors.append("无法确定带号，请在界面填写带号后重试")
        return res

    # 校验并整理环
    out = []
    for i, f in enumerate(feats, start=1):
        label = f["TBBH"] or ("第%d个地块" % i)
        if not f["rings"]:
            res.errors.append("%s：没有坐标行" % label)
            continue
        if len(f["rings"]) > 1 and f["seqs"][0] != 1:
            res.errors.append("%s：缺少序号 1 的外环" % label)
            continue
        if len(f["rings"]) == 1 and f["seqs"][0] != 1:
            res.warnings.append("%s：环序号不是 1（%d），已按外环处理" % (label, f["seqs"][0]))
        if len(set(f["seqs"])) != len(f["seqs"]):
            res.errors.append("%s：同一序号出现多次（多部件），无法还原" % label)
            continue
        rings = []
        for k, (seq, ring) in enumerate(zip(f["seqs"], f["rings"])):
            if len(ring) < 3:
                res.errors.append("%s：序号 %d 的环只有 %d 个点" % (label, seq, len(ring)))
                break
            r = list(ring)
            if r[0] != r[-1]:
                r.append(r[0])
                res.warnings.append("%s：序号 %d 的环末点未闭合，已自动闭合" % (label, seq))
            # 方向规整：外环顺时针、洞逆时针
            want_cw = (k == 0)
            if (signed_area(r) < 0) != want_cw:
                r = reverse_keep_start(r)
                res.warnings.append("%s：序号 %d 环方向反向，已规整" % (label, seq))
            rings.append(r)
        if len(rings) != len(f["rings"]):
            continue
        try:
            np_head = int(float(f["npts"]))
            np_real = sum(len(r) for r in rings)
            if abs(np_head - np_real) > 0 and np_head != np_real:
                res.warnings.append("%s：表头点数 %s 与实际 %d 不一致" % (label, f["npts"], np_real))
        except Exception:
            pass
        if not f["TBBH"]:
            pass      # 已在末尾汇总为一条警告
        out.append({"rings": rings, "TBBH": f["TBBH"], "TBMC": f.get("TBMC") or f.get("name") or "",
                    "TBMJ": f["TBMJ"], "SJNF": f["SJNF"],
                    "PDJB": f["PDJB"] or "1", "DLYT": f["DLYT"], "DLMC": f["DLMC"],
                    "GDZL": f["GDZL"], "BZ": f["BZ"]})
    if res.errors:
        return res

    for _k, _cn in (("TBBH", "图斑编号"), ("TBMJ", "图斑面积"), ("SJNF", "补充耕地实施年份"),
                    ("DLYT", "地块用途"), ("DLMC", "地类"), ("GDZL", "耕地质量等级")):
        _n = sum(1 for _f in out if not str(_f.get(_k, "") or "").strip())
        if _n:
            res.warnings.append("%d 个地块的【%s(%s)】为空，shp 中该字段留空" % (_n, _cn, _k))

    out_dir = opts.get("out_dir") or os.path.dirname(os.path.abspath(txt_path))
    out_name = opts.get("out_name") or (os.path.splitext(os.path.basename(txt_path))[0] + ".shp")
    if not out_name.lower().endswith(".shp"):
        out_name += ".shp"
    base = os.path.join(out_dir, os.path.splitext(out_name)[0])
    if os.path.exists(base + ".shp"):
        k = 1
        while os.path.exists("%s_%d.shp" % (base, k)):
            k += 1
        base = "%s_%d" % (base, k)
        res.renamed = True
    try:
        write_shapefile(base, out, zone)
    except Exception as e:
        res.errors.append("写 shp 失败：%s" % e)
        return res

    res.ok = True
    res.out_path = base + ".shp"
    res.count = len(out)
    return res


# ============================ SHP → KML ============================
KML_STYLE_ID = "quotaPolygon"
KML_LABEL_STYLE_ID = "quotaLabel"
KML_LINE_COLOR = "ff0000ff"      # KML 颜色串为 aabbggrr：不透明 + 纯红
KML_LINE_WIDTH = 2               # 单位是屏幕像素，不随缩放变粗
KML_FILL_COLOR = "00000000"      # 完全透明


def _footpoint(north, a=A_CGCS2000, e2=E2_CGCS2000):
    lat = north / (a * (1 - e2 / 4.0 - 3 * e2 ** 2 / 64.0 - 5 * e2 ** 3 / 256.0))
    for _ in range(10):
        m = _meridian_arc(lat, a, e2)
        d = (m - north) / (a * (1 - e2) / (1 - e2 * math.sin(lat) ** 2) ** 1.5)
        lat -= d
        if abs(d) < 1e-13:
            break
    return lat


def gk_inverse(east, north, zone, a=A_CGCS2000, e2=E2_CGCS2000):
    """CGCS2000 高斯 3 度带反算：(东坐标, 北坐标) -> (纬度, 经度)，单位度"""
    x = float(east)
    if abs(x) >= 1e6:
        x = math.fmod(abs(x), 1000000.0)
    x -= 500000.0
    lat1 = _footpoint(north, a, e2)
    t1 = math.tan(lat1)
    c1 = e2 / (1 - e2) * math.cos(lat1) ** 2
    n1 = a / math.sqrt(1 - e2 * math.sin(lat1) ** 2)
    m1 = a * (1 - e2) / (1 - e2 * math.sin(lat1) ** 2) ** 1.5
    dd = x / n1
    lat = lat1 - (n1 * t1 / m1) * (dd ** 2 / 2.0
          - (5 + 3 * t1 ** 2 + c1 - 9 * c1 * t1 ** 2) * dd ** 4 / 24.0
          + (61 + 90 * t1 ** 2 + 45 * t1 ** 4) * dd ** 6 / 720.0)
    lon = (dd - (1 + 2 * t1 ** 2 + c1) * dd ** 3 / 6.0
           + (5 - 2 * c1 + 28 * t1 ** 2 - 3 * c1 ** 2 + 8 * c1 * t1 ** 2
              + 24 * t1 ** 4) * dd ** 5 / 120.0) / math.cos(lat1)
    return math.degrees(lat), zone * 3.0 + math.degrees(lon)


def _xml_esc(s):
    s = "" if s is None else str(s)
    return (s.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _kml_coords(ring):
    return "\n            ".join("%s,%s,0" % (fmt(p[0], 7), fmt(p[1], 7)) for p in ring)


def _poly_centroid(pair):
    """面（外环 - 洞）的面积加权质心；退化时退回顶点平均"""
    outer, holes = pair
    s = sx = sy = 0.0
    for ring in [outer] + holes:
        for i in range(len(ring) - 1):
            x1, y1 = ring[i]
            x2, y2 = ring[i + 1]
            cr = x1 * y2 - x2 * y1
            s += cr
            sx += (x1 + x2) * cr
            sy += (y1 + y2) * cr
    if abs(s) > 1e-18:
        return (sx / (3.0 * s), sy / (3.0 * s))
    xs = [p[0] for p in outer]
    ys = [p[1] for p in outer]
    return (sum(xs) / len(xs), sum(ys) / len(ys))



def shp2kml(shp_path, opts):
    """面 shp -> kml（红边线、无填充、按字段复合标注）。opts: zone/out_dir/out_name/label_fields/sep/kmz"""
    res = ConvertResult()
    base = os.path.splitext(shp_path)[0]
    dbf_path = base + ".dbf"
    prj_path = base + ".prj"

    if not os.path.isfile(prj_path):
        res.errors.append("缺少 .prj 投影文件，无法确认坐标系（请先定义投影）")
        return res
    with open(prj_path, "r", encoding="utf-8", errors="ignore") as f:
        proj = parse_prj(f.read())
    if not proj["is_cgcs2000"]:
        res.errors.append("坐标系不是 2000 国家大地坐标系（.prj 为：%s），已停止。" %
                          (proj["name"] or "未知"))
        return res

    if not os.path.isfile(dbf_path):
        res.errors.append("缺少 .dbf 属性文件")
        return res
    dbf_fields, rows = read_dbf(dbf_path)
    dbf_names = [f[0] for f in dbf_fields]
    mapping, used_ini = load_mapping(opts.get("ini_path") or
                                     os.path.join(os.path.dirname(os.path.abspath(shp_path)), INI_NAME))
    res.used_ini = used_ini

    shape_type, records = read_shp(shp_path)
    if not records:
        res.errors.append("shp 中没有任何面要素")
        return res
    if len(records) != len(rows):
        res.warnings.append("shp 要素数(%d) 与 dbf 记录数(%d) 不一致，按较小值处理" %
                            (len(records), len(rows)))

    is_geo = not proj["is_projected"]
    geom_zone = None
    if not is_geo:
        for _parts, _rings in records:
            for _r in _rings:
                for _p in _r:
                    if abs(_p[0]) >= 1e6:
                        geom_zone = int(abs(_p[0]) // 1e6)
                        break
                if geom_zone:
                    break
            if geom_zone:
                break
    zone = opts.get("zone") or geom_zone or proj.get("zone")
    if (not is_geo) and not zone:
        res.errors.append("无法自动识别带号，请在界面填写带号后重试")
        return res
    if (not is_geo) and zone:
        zone = int(zone)

    def to_lonlat(p):
        x, y = p
        if is_geo:
            return x, y
        lat, lon = gk_inverse(x, y, zone)
        return lon, lat

    label_fields = [f for f in (opts.get("label_fields") or []) if f in dbf_names]
    sep = opts.get("sep")
    if sep is None:
        sep = " "

    placemarks = []
    label_pms = []
    n_feat = min(len(records), len(rows))
    for idx in range(n_feat):
        parts, rings = records[idx]
        row = rows[idx]
        tb = (row.get(mapping.get("TBBH", "TBBH"), "") or "").strip()
        label = tb or ("第%d个要素" % (idx + 1))

        if not rings:
            res.warnings.append("%s：图形为空（Null Shape），已跳过" % label)
            continue

        rings_ll = []
        for r in rings:
            r2 = close_ring([to_lonlat(p) for p in r])
            if len(r2) < 4:
                res.warnings.append("%s：存在顶点少于 3 个的环，已跳过该环" % label)
                continue
            rings_ll.append(r2)
        if not rings_ll:
            res.warnings.append("%s：没有有效环，已跳过" % label)
            continue

        # 环拓扑：以包含关系判定外环与洞
        n_r = len(rings_ll)
        a_abs = [abs(signed_area(r)) for r in rings_ll]
        parent = [-1] * n_r
        for i in range(n_r):
            best = -1
            for j in range(n_r):
                if i == j or a_abs[j] <= a_abs[i]:
                    continue
                if point_in_ring(rings_ll[i][0], rings_ll[j]):
                    if best == -1 or a_abs[j] < a_abs[best]:
                        best = j
            parent[i] = best

        depth = [0] * n_r
        for i in range(n_r):
            d = 0
            k = parent[i]
            while k != -1:
                d += 1
                k = parent[k]
            depth[i] = d

        outers = [i for i in range(n_r) if depth[i] == 0]
        if not outers:
            res.warnings.append("%s：环的包含关系无法判定（无最外层环），已跳过" % label)
            continue
        if len(outers) > 1:
            res.warnings.append("%s：属多部件图斑（%d 个部件），已按 MultiGeometry 输出" %
                                (label, len(outers)))
        if max(depth) > 1:
            res.warnings.append("%s：存在洞中岛（嵌套超过 2 层），只输出前两层" % label)

        polys = []
        for oi in outers:
            outer = list(rings_ll[oi])
            if signed_area(outer) < 0:          # KML 规范：外环逆时针
                outer = reverse_keep_start(outer)
            holes = []
            for i in range(n_r):
                if parent[i] != oi or depth[i] != 1:
                    continue
                h = list(rings_ll[i])
                if signed_area(h) > 0:          # 洞顺时针
                    h = reverse_keep_start(h)
                holes.append(h)
            polys.append((outer, holes))

        if label_fields:
            txts = []
            for f in label_fields:
                v = (row.get(f, "") or "").strip()
                if v:
                    txts.append(v)
            name = sep.join(txts) if txts else label
        else:
            name = label

        pm = ["  <Placemark>",
              "    <name>%s</name>" % _xml_esc(name),
              "    <styleUrl>#%s</styleUrl>" % KML_STYLE_ID,
              "    <ExtendedData>"]
        for k in FIELD_CN:
            fn = mapping.get(k) or k
            pm.append('      <Data name="%s"><value>%s</value></Data>' %
                      (_xml_esc(FIELD_CN[k]), _xml_esc((row.get(fn, "") or "").strip())))
        pm.append("    </ExtendedData>")

        def _poly(pair, ind):
            outer, holes = pair
            s = [ind + "<Polygon>",
                 ind + "  <outerBoundaryIs><LinearRing><coordinates>",
                 ind + "      " + _kml_coords(outer),
                 ind + "  </coordinates></LinearRing></outerBoundaryIs>"]
            for h in holes:
                s.append(ind + "  <innerBoundaryIs><LinearRing><coordinates>")
                s.append(ind + "      " + _kml_coords(h))
                s.append(ind + "  </coordinates></LinearRing></innerBoundaryIs>")
            s.append(ind + "</Polygon>")
            return s

        if len(polys) == 1:
            pm += _poly(polys[0], "    ")
        else:
            pm.append("    <MultiGeometry>")
            for pair in polys:
                pm += _poly(pair, "      ")
            pm.append("    </MultiGeometry>")
        pm.append("  </Placemark>")
        placemarks.append("\n".join(pm))

        # 质心文字标注点：奥维等看图软件不会在“面”上绘制名称，必须另给一个点地标
        biggest = polys[0]
        for pair in polys[1:]:
            if abs(signed_area(pair[0])) > abs(signed_area(biggest[0])):
                biggest = pair
        cx, cy = _poly_centroid(biggest)
        label_pms.append("\n".join([
            "  <Placemark>",
            "    <name>%s</name>" % _xml_esc(name),
            "    <styleUrl>#%s</styleUrl>" % KML_LABEL_STYLE_ID,
            "    <Point><coordinates>%s,%s,0</coordinates></Point>" % (fmt(cx, 7), fmt(cy, 7)),
            "  </Placemark>"]))

    placemarks.extend(label_pms)

    if not placemarks:
        res.errors.append("没有任何可输出的图斑")
        return res

    out_dir = opts.get("out_dir") or os.path.dirname(os.path.abspath(shp_path))
    out_name = opts.get("out_name") or (os.path.splitext(os.path.basename(shp_path))[0] + ".kml")
    if not out_name.lower().endswith(".kml"):
        if out_name.lower().endswith(".kmz"):
            out_name = out_name[:-4] + ".kml"
        else:
            out_name += ".kml"
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    out_path = os.path.join(out_dir, out_name)
    final_path = out_path
    if os.path.exists(final_path):
        stem, ext = os.path.splitext(out_path)
        k = 1
        while os.path.exists("%s_%d%s" % (stem, k, ext)):
            k += 1
        final_path = "%s_%d%s" % (stem, k, ext)
        res.renamed = True

    doc_name = os.path.splitext(os.path.basename(final_path))[0]
    head = ['<?xml version="1.0" encoding="UTF-8"?>',
            '<kml xmlns="http://www.opengis.net/kml/2.2">',
            '<Document>',
            "  <name>%s</name>" % _xml_esc(doc_name),
            "  <description>%s</description>" % _xml_esc("SHP转坐标 导出（红边线、无填充）"),
            '  <Style id="%s">' % KML_STYLE_ID,
            '    <LineStyle><color>%s</color><width>%d</width></LineStyle>' %
            (KML_LINE_COLOR, KML_LINE_WIDTH),
            '    <PolyStyle><color>%s</color><fill>0</fill><outline>1</outline></PolyStyle>' %
            KML_FILL_COLOR,
            '    <LabelStyle><scale>1</scale><color>%s</color></LabelStyle>' % KML_LINE_COLOR,
            "  </Style>",
            '  <Style id="%s">' % KML_LABEL_STYLE_ID,
            "    <IconStyle><scale>0.35</scale><color>%s</color></IconStyle>" % KML_LINE_COLOR,
            '    <LabelStyle><scale>1.1</scale><color>%s</color></LabelStyle>' % KML_LINE_COLOR,
            "  </Style>"]
    text = "\n".join(head + placemarks + ["</Document>", "</kml>", ""])

    try:
        with open(final_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except Exception:
        res.errors.append("写入 kml 失败：\n" + traceback.format_exc())
        return res

    res.out_path = final_path
    res.count = len(placemarks) - len(label_pms)
    res.ok = True

    if opts.get("kmz"):
        import zipfile
        kmz_base = os.path.splitext(final_path)[0]
        kmz_path = kmz_base + ".kmz"
        if os.path.exists(kmz_path):
            k = 1
            while os.path.exists("%s_%d.kmz" % (kmz_base, k)):
                k += 1
            kmz_path = "%s_%d.kmz" % (kmz_base, k)
        try:
            zf = zipfile.ZipFile(kmz_path, "w", zipfile.ZIP_DEFLATED)
            try:
                zf.writestr("doc.kml", text.encode("utf-8"))
            finally:
                zf.close()
            res.kmz_path = kmz_path
        except Exception:
            res.warnings.append("kml 已生成，但打包 kmz 失败：\n" + traceback.format_exc())

    return res


# ============================ 界面 ============================
class App(object):
    def __init__(self, root):
        self.root = root
        root.title(APP_TITLE)
        root.geometry("900x680")

        nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True, padx=8, pady=(8, 0))
        self.tab1 = ttk.Frame(nb)
        self.tab2 = ttk.Frame(nb)
        nb.add(self.tab1, text="  SHP → 坐标TXT  ")
        nb.add(self.tab2, text="  坐标TXT → SHP模板  ")
        self.tab3 = ttk.Frame(nb)
        nb.add(self.tab3, text="  SHP → KML  ")

        self.var_prog = tk.StringVar(value="就绪")
        self.cfg = load_settings()
        self.build_tab1(self.tab1)
        self.build_tab2(self.tab2)
        self.build_tab3(self.tab3)

        bar = ttk.Frame(root, padding=(8, 4))
        bar.pack(fill="x")
        ttk.Label(bar, textvariable=self.var_prog, foreground="#1a6fb0").pack(side="left")
        self.var_remember = tk.BooleanVar(value=bool(self.cfg.get("remember")))
        ttk.Checkbutton(bar, text="记住上次选择（点号规则、KML 标注字段）",
                        variable=self.var_remember,
                        command=self.toggle_remember).pack(side="right")

        box = ttk.Frame(root, padding=8)
        box.pack(fill="both", expand=True)
        self.log = ScrolledText(box, height=16, wrap="word")
        self.log.pack(fill="both", expand=True)
        self.log.configure(state="disabled")
        self.log.tag_config("err", foreground="#c0392b")
        self.log.tag_config("warn", foreground="#b8860b")
        self.log.tag_config("ok", foreground="#1e7b34")

    # ---------- 公共 ----------
    def toggle_remember(self):
        on = bool(self.var_remember.get())
        self.cfg["remember"] = on
        if on:
            self.cfg["point_rule"] = self.var_rule.get() or RULE_DEFAULT
            self.cfg["label_fields"] = list(self.lst_sel.get(0, "end"))
            ok = save_settings(self.cfg)
            if ok:
                self.write("已开启记忆：下次打开沿用当前点号规则与 KML 标注字段", "ok")
            else:
                self.write("已开启记忆，但设置文件写不进去（目录只读？）", "warn")
        else:
            self.cfg["remember"] = False
            drop_settings()
            self.write("已关闭记忆：不再生成 设置.ini（已有的也删掉了），下次打开按默认值", "ok")

    def write(self, text, tag=None):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n", tag)
        self.log.see("end")
        self.log.configure(state="disabled")
        self.root.update_idletasks()

    def clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def set_icon(self):
        try:
            self.root.iconbitmap(default="")
        except Exception:
            pass

    # ---------- 页1：SHP → TXT ----------
    def build_tab1(self, frm):
        pad = {"padx": 6, "pady": 4}
        inner = ttk.Frame(frm, padding=8)
        inner.pack(fill="x")

        ttk.Label(inner, text="SHP 文件：").grid(row=0, column=0, sticky="w", **pad)
        self.var_shp = tk.StringVar()
        ttk.Entry(inner, textvariable=self.var_shp, width=70).grid(row=0, column=1, columnspan=3, sticky="we", **pad)
        ttk.Button(inner, text="浏览…", command=self.pick_shp, width=10).grid(row=0, column=4, **pad)

        self.var_proj = tk.StringVar(value="投影识别：未选择文件")
        ttk.Label(inner, textvariable=self.var_proj, foreground="#1a6fb0").grid(
            row=1, column=1, columnspan=4, sticky="w", **pad)

        ttk.Label(inner, text="带号：").grid(row=2, column=0, sticky="w", **pad)
        self.var_zone = tk.StringVar()
        ttk.Entry(inner, textvariable=self.var_zone, width=8).grid(row=2, column=1, sticky="w", **pad)
        ttk.Label(inner, text="（可不填，留空=按 .prj 自动识别）", foreground="#888").grid(
            row=2, column=2, columnspan=2, sticky="w", **pad)

        ttk.Label(inner, text="数据产生单位：").grid(row=3, column=0, sticky="w", **pad)
        self.var_unit = tk.StringVar(value="国土资源部")
        ttk.Entry(inner, textvariable=self.var_unit, width=30).grid(row=3, column=1, sticky="w", **pad)
        ttk.Label(inner, text="数据产生日期：").grid(row=3, column=2, sticky="w", **pad)
        self.var_date = tk.StringVar(value=datetime.date.today().strftime("%Y-%m-%d"))
        ttk.Entry(inner, textvariable=self.var_date, width=14).grid(row=3, column=3, sticky="w", **pad)

        ttk.Label(inner, text="输出目录：").grid(row=4, column=0, sticky="w", **pad)
        self.var_outdir = tk.StringVar()
        ttk.Entry(inner, textvariable=self.var_outdir, width=56).grid(row=4, column=1, columnspan=2, sticky="we", **pad)
        ttk.Button(inner, text="选目录", command=self.pick_dir, width=10).grid(row=4, column=3, sticky="w", **pad)

        ttk.Label(inner, text="输出文件名：").grid(row=5, column=0, sticky="w", **pad)
        self.var_outname = tk.StringVar()
        ttk.Entry(inner, textvariable=self.var_outname, width=40).grid(row=5, column=1, columnspan=2, sticky="w", **pad)

        ttk.Label(inner, text="点号规则：").grid(row=6, column=0, sticky="w", **pad)
        self.var_rule = tk.StringVar(value=self.cfg.get("point_rule") or RULE_DEFAULT)
        ttk.Combobox(inner, textvariable=self.var_rule, width=26, state="readonly",
                     values=[RULE_DEFAULT, RULE_CONT]).grid(row=6, column=1, sticky="w", **pad)
        ttk.Label(inner, text="（默认规则＝闭合点回本环首点号）", foreground="#888").grid(
            row=6, column=2, columnspan=2, sticky="w", **pad)

        ttk.Button(inner, text="开始转换", command=self.run_shp2txt, width=16).grid(row=7, column=1, sticky="w", **pad)
        inner.columnconfigure(1, weight=1)

    # ---------- 页2：TXT → SHP ----------
    def build_tab2(self, frm):
        pad = {"padx": 6, "pady": 4}
        inner = ttk.Frame(frm, padding=8)
        inner.pack(fill="x")

        ttk.Label(inner, text="坐标 TXT：").grid(row=0, column=0, sticky="w", **pad)
        self.var_txt = tk.StringVar()
        ttk.Entry(inner, textvariable=self.var_txt, width=70).grid(row=0, column=1, columnspan=3, sticky="we", **pad)
        ttk.Button(inner, text="浏览…", command=self.pick_txt, width=10).grid(row=0, column=4, **pad)

        self.var_txtinfo = tk.StringVar(value="表头识别：未选择文件")
        ttk.Label(inner, textvariable=self.var_txtinfo, foreground="#1a6fb0").grid(
            row=1, column=1, columnspan=4, sticky="w", **pad)

        ttk.Label(inner, text="带号：").grid(row=2, column=0, sticky="w", **pad)
        self.var_zone2 = tk.StringVar()
        ttk.Entry(inner, textvariable=self.var_zone2, width=8).grid(row=2, column=1, sticky="w", **pad)
        ttk.Label(inner, text="（可不填，留空=按 txt 表头“带号=”或坐标前缀）", foreground="#888").grid(
            row=2, column=2, columnspan=2, sticky="w", **pad)

        ttk.Label(inner, text="输出目录：").grid(row=3, column=0, sticky="w", **pad)
        self.var_outdir2 = tk.StringVar()
        ttk.Entry(inner, textvariable=self.var_outdir2, width=56).grid(row=3, column=1, columnspan=2, sticky="we", **pad)
        ttk.Button(inner, text="选目录", command=self.pick_dir2, width=10).grid(row=3, column=3, sticky="w", **pad)

        ttk.Label(inner, text="输出文件名：").grid(row=4, column=0, sticky="w", **pad)
        self.var_outname2 = tk.StringVar()
        ttk.Entry(inner, textvariable=self.var_outname2, width=40).grid(row=4, column=1, columnspan=2, sticky="w", **pad)

        ttk.Button(inner, text="开始还原", command=self.run_txt2shp, width=16).grid(row=5, column=1, sticky="w", **pad)
        ttk.Label(inner, text="生成 .shp/.shx/.dbf/.prj 四个文件，属性表按 9 个规范字段填写（含图斑名称 TBMC）；\n"
                              "序号 1 为外环、2 及以后为洞，几何与坐标完全按 txt 还原。",
                  foreground="#666").grid(row=6, column=1, columnspan=3, sticky="w", **pad)
        inner.columnconfigure(1, weight=1)

    # ---------- 页3：SHP → KML ----------
    def build_tab3(self, frm):
        pad = {"padx": 6, "pady": 3}
        inner = ttk.Frame(frm, padding=8)
        inner.pack(fill="both", expand=True)

        ttk.Label(inner, text="SHP 文件：").grid(row=0, column=0, sticky="w", **pad)
        self.var_shp3 = tk.StringVar()
        ttk.Entry(inner, textvariable=self.var_shp3, width=70).grid(row=0, column=1, columnspan=3, sticky="we", **pad)
        ttk.Button(inner, text="浏览…", command=self.pick_shp3, width=10).grid(row=0, column=4, **pad)

        self.var_proj3 = tk.StringVar(value="投影识别：未选择文件")
        ttk.Label(inner, textvariable=self.var_proj3, foreground="#1a6fb0").grid(
            row=1, column=1, columnspan=4, sticky="w", **pad)

        ttk.Label(inner, text="带号：").grid(row=2, column=0, sticky="w", **pad)
        self.var_zone3 = tk.StringVar()
        ttk.Entry(inner, textvariable=self.var_zone3, width=8).grid(row=2, column=1, sticky="w", **pad)
        ttk.Label(inner, text="（可不填，留空=按坐标前缀/.prj 自动识别）", foreground="#888").grid(
            row=2, column=2, columnspan=2, sticky="w", **pad)

        ttk.Label(inner, text="标注字段：").grid(row=3, column=0, sticky="nw", **pad)
        fbox = ttk.Frame(inner)
        fbox.grid(row=3, column=1, columnspan=4, sticky="we", **pad)

        box1 = ttk.LabelFrame(fbox, text="dbf 全部字段", padding=4)
        box1.pack(side="left", fill="both", expand=True)
        self.lst_all = tk.Listbox(box1, height=7, exportselection=False)
        self.lst_all.pack(side="left", fill="both", expand=True)
        sb1 = ttk.Scrollbar(box1, orient="vertical", command=self.lst_all.yview)
        sb1.pack(side="right", fill="y")
        self.lst_all.configure(yscrollcommand=sb1.set)
        self.lst_all.bind("<Double-Button-1>", lambda e: self.kml_add())

        mid = ttk.Frame(fbox)
        mid.pack(side="left", padx=6)
        ttk.Button(mid, text="添加 →", width=9, command=self.kml_add).pack(pady=2)
        ttk.Button(mid, text="← 移除", width=9, command=self.kml_del).pack(pady=2)
        ttk.Button(mid, text="上移", width=9, command=lambda: self.kml_move(-1)).pack(pady=2)
        ttk.Button(mid, text="下移", width=9, command=lambda: self.kml_move(1)).pack(pady=2)
        ttk.Button(mid, text="清空", width=9, command=self.kml_clear).pack(pady=2)

        box2 = ttk.LabelFrame(fbox, text="标注内容（按顺序用分隔符拼接）", padding=4)
        box2.pack(side="left", fill="both", expand=True)
        self.lst_sel = tk.Listbox(box2, height=7, exportselection=False)
        self.lst_sel.pack(side="left", fill="both", expand=True)
        sb2 = ttk.Scrollbar(box2, orient="vertical", command=self.lst_sel.yview)
        sb2.pack(side="right", fill="y")
        self.lst_sel.configure(yscrollcommand=sb2.set)
        self.lst_sel.bind("<Double-Button-1>", lambda e: self.kml_del())

        ttk.Label(inner, text="分隔符：").grid(row=4, column=0, sticky="w", **pad)
        self.var_sep = tk.StringVar(value=" ")
        ttk.Entry(inner, textvariable=self.var_sep, width=10).grid(row=4, column=1, sticky="w", **pad)
        self.var_kmz = tk.BooleanVar(value=False)
        ttk.Checkbutton(inner, text="同时生成 .kmz（打包 kml，方便分发）",
                        variable=self.var_kmz).grid(row=4, column=2, columnspan=2, sticky="w", **pad)

        ttk.Label(inner, text="输出目录：").grid(row=5, column=0, sticky="w", **pad)
        self.var_outdir3 = tk.StringVar()
        ttk.Entry(inner, textvariable=self.var_outdir3, width=56).grid(row=5, column=1, columnspan=2, sticky="we", **pad)
        ttk.Button(inner, text="选目录", command=self.pick_dir3, width=10).grid(row=5, column=3, sticky="w", **pad)

        ttk.Label(inner, text="输出文件名：").grid(row=6, column=0, sticky="w", **pad)
        self.var_outname3 = tk.StringVar()
        ttk.Entry(inner, textvariable=self.var_outname3, width=40).grid(row=6, column=1, columnspan=2, sticky="w", **pad)

        ttk.Button(inner, text="开始生成", command=self.run_shp2kml, width=16).grid(row=7, column=1, sticky="w", **pad)
        ttk.Label(inner, text="红边线、面内透明无填充；标注挂在地块质心；洞按内环保留；\n"
                              "多部件按 MultiGeometry 输出并给提示；KML 固定 UTF-8 编码。",
                  foreground="#666").grid(row=8, column=1, columnspan=4, sticky="w", **pad)
        inner.columnconfigure(1, weight=1)

    # ---------- 交互 ----------
    def pick_shp(self):
        p = filedialog.askopenfilename(title="选择 shp 文件",
                                       filetypes=[("Shapefile", "*.shp"), ("所有文件", "*.*")])
        if not p:
            return
        self.var_shp.set(p)
        base = os.path.splitext(p)[0]
        prj = base + ".prj"
        if os.path.isfile(prj):
            with open(prj, "r", encoding="utf-8", errors="ignore") as f:
                info = parse_prj(f.read())
            if info["is_cgcs2000"]:
                z = info["zone"] if info["zone"] else "未知"
                kind = "投影坐标" if info["is_projected"] else "地理坐标(经纬度)"
                self.var_proj.set("投影识别：CGCS2000 · %s · 3度带 · 带号 %s" % (kind, z))
            else:
                self.var_proj.set("投影识别：非 CGCS2000（%s），将拒绝转换" % (info["name"] or "未知"))
        else:
            self.var_proj.set("投影识别：缺少 .prj")
        self.var_outdir.set(os.path.dirname(p))
        self.var_outname.set(os.path.splitext(os.path.basename(p))[0] + ".txt")

    def pick_dir3(self):
        d = filedialog.askdirectory(title="选择输出目录")
        if d:
            self.var_outdir3.set(d)

    # ---------- 页3：标注字段 ----------
    def kml_add(self):
        sel = list(self.lst_all.curselection())
        if not sel:
            return
        have = list(self.lst_sel.get(0, "end"))
        for i in sel:
            f = self.lst_all.get(i)
            if f not in have:
                self.lst_sel.insert("end", f)
                have.append(f)

    def kml_del(self):
        sel = list(self.lst_sel.curselection())
        if not sel:
            return
        for i in reversed(sel):
            self.lst_sel.delete(i)

    def kml_move(self, step):
        sel = list(self.lst_sel.curselection())
        if not sel:
            return
        i = sel[0]
        j = i + step
        n = self.lst_sel.size()
        if j < 0 or j >= n:
            return
        v = self.lst_sel.get(i)
        self.lst_sel.delete(i)
        self.lst_sel.insert(j, v)
        self.lst_sel.selection_clear(0, "end")
        self.lst_sel.selection_set(j)
        self.lst_sel.see(j)

    def kml_clear(self):
        self.lst_sel.delete(0, "end")

    def pick_shp3(self):
        p = filedialog.askopenfilename(title="选择 shp 文件",
                                       filetypes=[("Shapefile", "*.shp"), ("所有文件", "*.*")])
        if not p:
            return
        self.var_shp3.set(p)
        base = os.path.splitext(p)[0]
        prj = base + ".prj"
        if os.path.isfile(prj):
            with open(prj, "r", encoding="utf-8", errors="ignore") as f:
                info = parse_prj(f.read())
            if info["is_cgcs2000"]:
                z = info["zone"] if info["zone"] else "未知"
                kind = "投影坐标" if info["is_projected"] else "地理坐标(经纬度)"
                self.var_proj3.set("投影识别：CGCS2000 · %s · 3度带 · 带号 %s" % (kind, z))
            else:
                self.var_proj3.set("投影识别：非 CGCS2000（%s），将拒绝转换" % (info["name"] or "未知"))
        else:
            self.var_proj3.set("投影识别：缺少 .prj")
        self.var_outdir3.set(os.path.dirname(p))
        self.var_outname3.set(os.path.splitext(os.path.basename(p))[0] + ".kml")

        self.lst_all.delete(0, "end")
        self.lst_sel.delete(0, "end")
        dbf = base + ".dbf"
        if not os.path.isfile(dbf):
            self.write("没有找到同名 .dbf，无法读取字段列表", "warn")
            return
        try:
            fields, rows = read_dbf(dbf)
        except Exception:
            self.write("读取 dbf 失败：\n" + traceback.format_exc(), "err")
            return
        names = [f[0] for f in fields]
        for nm in names:
            self.lst_all.insert("end", nm)
        pick = [x for x in (self.cfg.get("label_fields") or []) if x in names]
        if not pick:
            # 默认标注固定用图斑编号 TBBH（v2.0 起不再因 TBMC 存在而改用名称）
            pick = ["TBBH"] if "TBBH" in names else (names[:1] or [])
        for nm in pick:
            self.lst_sel.insert("end", nm)
        self.write("已读取 %d 个字段，当前标注：%s" % (len(names), "、".join(pick) or "无"))

    def run_shp2kml(self):
        shp = self.var_shp3.get().strip()
        if not shp or not os.path.isfile(shp):
            messagebox.showwarning("提示", "请先选择一个有效的 shp 文件")
            return
        zone = self._read_zone(self.var_zone3)
        if zone is False:
            return
        fields = list(self.lst_sel.get(0, "end"))
        opts = {
            "zone": zone,
            "out_dir": self.var_outdir3.get().strip() or os.path.dirname(shp),
            "out_name": self.var_outname3.get().strip(),
            "label_fields": fields,
            "sep": self.var_sep.get(),
            "kmz": bool(self.var_kmz.get()),
            "ini_path": os.path.join(os.path.dirname(os.path.abspath(shp)), INI_NAME),
        }
        self.clear_log()
        self.var_prog.set("生成 KML…")
        self.root.update_idletasks()
        try:
            self.cfg["label_fields"] = fields
            if self.var_remember.get():
                save_settings(self.cfg)
        except Exception:
            pass

        try:
            res = shp2kml(shp, opts)
        except Exception:
            self.write("发生异常：\n" + traceback.format_exc(), "err")
            self.var_prog.set("失败")
            return

        for w in res.warnings:
            self.write("  · " + w, "warn")
        if res.errors:
            self.write("未能生成，共 %d 处问题：" % len(res.errors), "err")
            for e in res.errors:
                self.write("  · " + e, "err")
            self.var_prog.set("已拦截")
            messagebox.showerror("未能生成", "\n".join(res.errors[:12]))
            return

        if getattr(res, "renamed", False):
            self.write("目标文件已存在，已另存为：%s" % os.path.basename(res.out_path), "warn")
        self.write("共生成 %d 个图斑 → %s" % (res.count, res.out_path), "ok")
        if getattr(res, "kmz_path", ""):
            self.write("已打包 KMZ → %s" % res.kmz_path, "ok")
        self.var_prog.set("完成：%d 个图斑" % res.count)

    def pick_dir(self):
        d = filedialog.askdirectory(title="选择输出目录")
        if d:
            self.var_outdir.set(d)

    def pick_txt(self):
        p = filedialog.askopenfilename(title="选择坐标 txt",
                                       filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")])
        if not p:
            return
        self.var_txt.set(p)
        try:
            header, feats = parse_coord_txt(p)
            self.var_txtinfo.set("表头识别：带号 %s · 地块 %d 个 · 坐标系 %s" % (
                header.get("带号", "无"), len(feats), header.get("坐标系", "未写")))
        except Exception as e:
            self.var_txtinfo.set("表头识别失败：%s" % e)
        self.var_outdir2.set(os.path.dirname(p))
        self.var_outname2.set(os.path.splitext(os.path.basename(p))[0] + ".shp")

    def pick_dir2(self):
        d = filedialog.askdirectory(title="选择输出目录")
        if d:
            self.var_outdir2.set(d)

    def _read_zone(self, var):
        t = var.get().strip()
        if not t:
            return None
        try:
            z = int(t)
        except Exception:
            messagebox.showwarning("提示", "带号需为 1~60 的整数，或留空自动识别")
            return False
        if z < 1 or z > 60:
            messagebox.showwarning("提示", "带号需为 1~60 的整数，或留空自动识别")
            return False
        return z

    def run_shp2txt(self):
        shp = self.var_shp.get().strip()
        if not shp or not os.path.isfile(shp):
            messagebox.showwarning("提示", "请先选择一个有效的 shp 文件")
            return
        zone = self._read_zone(self.var_zone)
        if zone is False:
            return
        opts = {
            "zone": zone,
            "unit": self.var_unit.get().strip(),
            "date": self.var_date.get().strip(),
            "out_dir": self.var_outdir.get().strip() or os.path.dirname(shp),
            "out_name": self.var_outname.get().strip(),
            "point_rule": self.var_rule.get() or RULE_DEFAULT,
            "ini_path": os.path.join(os.path.dirname(os.path.abspath(shp)), INI_NAME),
        }
        self.clear_log()
        self.var_prog.set("转换中…")
        self.root.update_idletasks()
        try:
            self.cfg["point_rule"] = opts["point_rule"]
            if self.var_remember.get():
                save_settings(self.cfg)
        except Exception:
            pass

        try:
            res = convert(shp, opts)
        except Exception:
            self.write("发生异常：\n" + traceback.format_exc(), "err")
            self.var_prog.set("失败")
            return

        if res.errors:
            self.write("转换被拦截，未生成文件。共 %d 处问题：" % len(res.errors), "err")
            for e in res.errors:
                self.write("  · " + e, "err")
            self.var_prog.set("已拦截")
            head = "\n".join(res.errors[:12])
            if len(res.errors) > 12:
                head += "\n… 共 %d 条，详见日志" % len(res.errors)
            messagebox.showerror("校验未通过", head)
            return

        if res.area_confirm and not opts.get("_force_area"):
            lines = ["面积与几何差异超过 1%（图斑面积 vs 几何净面积）："]
            for (lb, mj, geo, pc) in res.area_confirm[:10]:
                lines.append("  %s：字段 %s / 几何 %s，差 %s%%" % (lb, mj, geo, pc))
            if len(res.area_confirm) > 10:
                lines.append("  … 共 %d 条" % len(res.area_confirm))
            lines.append("\n是否继续输出？")
            if not messagebox.askyesno("面积差异提醒", "\n".join(lines)):
                self.write("用户取消，未生成文件。", "warn")
                self.var_prog.set("已取消")
                return
            opts["_force_area"] = True
            try:
                res = convert(shp, opts, force_area=True)
            except Exception:
                self.write("发生异常：\n" + traceback.format_exc(), "err")
                self.var_prog.set("失败")
                return

        if not res.ok:
            self.write("未生成文件。", "err")
            self.var_prog.set("失败")
            return

        for w in res.warnings:
            self.write("警告：" + w, "warn")
        self.write("已导出 %d 个地块 → %s" % (res.count, res.out_path), "ok")
        self.var_prog.set("完成：%d 个地块" % res.count)
        if res.renamed:
            messagebox.showinfo("重名提示",
                                "目标文件已存在，已自动另存为：\n%s" % os.path.basename(res.out_path))

    def run_txt2shp(self):
        txt = self.var_txt.get().strip()
        if not txt or not os.path.isfile(txt):
            messagebox.showwarning("提示", "请先选择一个有效的坐标 txt")
            return
        zone = self._read_zone(self.var_zone2)
        if zone is False:
            return
        opts = {
            "zone": zone,
            "out_dir": self.var_outdir2.get().strip() or os.path.dirname(txt),
            "out_name": self.var_outname2.get().strip(),
        }
        self.clear_log()
        self.var_prog.set("还原中…")
        self.root.update_idletasks()
        try:
            res = txt2shp(txt, opts)
        except Exception:
            self.write("发生异常：\n" + traceback.format_exc(), "err")
            self.var_prog.set("失败")
            return

        if res.errors:
            self.write("还原失败，未生成 shp。共 %d 处问题：" % len(res.errors), "err")
            for e in res.errors:
                self.write("  · " + e, "err")
            self.var_prog.set("已拦截")
            messagebox.showerror("解析未通过", "\n".join(res.errors[:12]))
            return

        for w in res.warnings:
            self.write("警告：" + w, "warn")
        self.write("已还原 %d 个地块 → %s（同名 .shx/.dbf/.prj 一并生成）" % (res.count, res.out_path), "ok")
        self.var_prog.set("完成：%d 个地块" % res.count)
        if res.renamed:
            messagebox.showinfo("重名提示", "目标 shp 已存在，已自动另存为：\n%s" % os.path.basename(res.out_path))


def main():
    root = tk.Tk()
    try:
        root.tk.call("tk", "scaling", 1.2)
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()