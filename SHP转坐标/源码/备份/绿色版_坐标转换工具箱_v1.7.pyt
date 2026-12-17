# -*- coding: gbk -*-
"""
坐标转换工具箱.pyt —— 补充耕地地块坐标 txt <-> shp 双向转换（ArcGIS Desktop 10.8.1 Python 工具箱）

用法：
  1) 把本文件放到任意固定目录（别放临时目录，ArcGIS 会记住路径）；
  2) ArcMap / ArcCatalog 打开 ArcToolbox 面板 -> 右键“ArcToolbox”-> 添加工具箱 ->
     选“Python 工具箱”，挑本文件；
  3) 工具箱“坐标转换工具箱”下有两个工具：
       · SHP -> 地块坐标TXT
       · 地块坐标TXT -> SHP模板
  依赖：ArcGIS Desktop 10.8.1 自带 arcpy，无需装任何第三方库。

两个工具共用同一套规则（与桌面版 SHP转坐标.exe 一致）：
  · 只认 2000国家大地坐标系 + 高斯 3 度带（38/39/40 带），其他坐标系直接报错；
  · 带号可留空自动识别：坐标前缀 > .prj > txt 表头；
  · 属性全部靠 dbf 字段映射（shp 同目录放 字段映射.ini 可改名）；
  · 地块名称自动“地块1、地块2…”；点号 J001 起，跨环连续，闭合点回本环首点号（默认规则，可切换为连续编号）；
  · 一个图斑多个外环（多部件）直接报错；洞允许，面积算净面积；
  · 面积与 TBMJ 差超阈值默认拦住，可勾选“仍然输出”强行出；
  · 必填为空拦截，坡度空按 1；坐标三位小数，面积四位小数，输出 ANSI(GBK)+CRLF；
  · 反向还原时 8 字段、洞、 38/39/40 带 .prj 一并生成。
"""

from __future__ import unicode_literals

import os
import re
import json
import math
import datetime
from decimal import Decimal, ROUND_HALF_UP

try:
    import configparser
except ImportError:
    import ConfigParser as configparser

import arcpy


INI_NAME = u"字段映射.ini"

FIELD_CN = [
    ("TBBH", u"图斑编号"),
    ("TBMJ", u"图斑面积"),
    ("SJNF", u"实施年份"),
    ("PDJB", u"坡度级别"),
    ("DLYT", u"地块用途"),
    ("DLMC", u"地类"),
    ("GDZL", u"耕地质量等级"),
    ("BZ", u"备注"),
]
FIELD_NAMES = [k for k, _ in FIELD_CN]
FIELD_CN_D = dict(FIELD_CN)
DEFAULT_MAP = dict((k, k) for k in FIELD_NAMES)

REQUIRED = ["TBBH", "TBMJ", "SJNF", "DLYT", "DLMC", "GDZL"]

A_CGCS2000 = 6378137.0
E2_CGCS2000 = 0.006694380022900787


# ============================ 数值格式 ============================
def fmt(v, nd):
    """四舍五入（ROUND_HALF_UP）保留 nd 位小数"""
    try:
        d = Decimal(repr(float(v))).quantize(Decimal(1).scaleb(-nd), rounding=ROUND_HALF_UP)
    except Exception:
        return str(v)
    return format(d, "f")


def trim_num(s):
    """数值文本去尾零：3.00 -> 3"""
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


# ============================ 投影 ============================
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
    return y * k + zone * 1000000 + 500000, x * k


# ============================ 几何工具 ============================
def signed_area(ring):
    """(东,北) 坐标，逆时针为正，顺时针为负"""
    s = 0.0
    for i in range(len(ring) - 1):
        x1, y1 = ring[i]
        x2, y2 = ring[i + 1]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def point_in_ring(pt, ring):
    x, y = pt
    inside = False
    for i in range(len(ring) - 1):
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
    if n < 4 or n > 3000:
        return False
    for i in range(n):
        p1, p2 = ring[i], ring[i + 1]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            if j == i + 1:
                continue
            if _seg_cross(p1, p2, ring[j], ring[j + 1]):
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


def rings_from_json(shape_json):
    """从 arcpy 的 SHAPE@JSON 取环，返回 [[(x,y),...], ...]"""
    if not shape_json:
        return []
    d = json.loads(shape_json)
    rings = d.get("rings")
    if rings is None:
        rings = d.get("curveRings") or []
    out = []
    for r in rings:
        pts = []
        for p in r:
            try:
                pts.append((float(p[0]), float(p[1])))
            except Exception:
                # 带曲线的环：段可能是 {"b":[...]} 结构，退化为取端点
                if isinstance(p, dict) and "b" in p:
                    pts.append((float(p["b"][0]), float(p["b"][1])))
        if len(pts) >= 2:
            out.append(pts)
    return out


# ============================ 字段映射 ============================
def load_mapping(ini_path):
    mapping = dict(DEFAULT_MAP)
    used = None
    if ini_path and os.path.isfile(ini_path):
        cp = configparser.ConfigParser()
        ok = True
        try:
            cp.read(ini_path, encoding="gbk")
        except Exception:
            ok = False
        if not ok or not cp.sections():
            cp = configparser.ConfigParser()
            try:
                cp.read(ini_path, encoding="utf-8")
            except Exception:
                return mapping, None
        if cp.sections():
            sec = None
            for s in cp.sections():
                if s.strip() in (u"字段映射", u"映射", "MAPPING"):
                    sec = s
                    break
            if sec is None:
                sec = cp.sections()[0]
            for k in FIELD_NAMES:
                if cp.has_option(sec, k):
                    v = cp.get(sec, k).strip()
                    if v:
                        mapping[k] = v
            used = ini_path
    return mapping, used


def zone_from_sr(sr):
    """从空间参考里抠 3 度带号"""
    try:
        if sr is None or sr.type != "Projected":
            return None
        fe = sr.falseEasting
        if fe and abs(fe) > 1e6:
            z = int(round((abs(fe) - 500000.0) / 1e6))
            if 1 <= z <= 60:
                return z
        cm = sr.centralMeridian
        if cm:
            z = int(round(cm / 3.0))
            if 1 <= z <= 60:
                return z
    except Exception:
        pass
    return None


def read_prj_info(prj_path_or_shp):
    """读 .prj 文本，返回 (是否投影, 是否2000, 带号, 坐标系名, 中央经线)；读不到返回 None"""
    p = prj_path_or_shp or ""
    if p.lower().endswith(".shp"):
        p = p[:-4] + ".prj"
    if not os.path.isfile(p):
        return None
    fp = open(p, "rb")
    try:
        raw = fp.read()
    finally:
        fp.close()
    text = raw.decode("utf-8", "ignore")
    up = text.upper()
    if not up.strip():
        return None
    is_proj = up.lstrip().startswith("PROJCS")
    is_2000 = ("CGCS2000" in up) or ("CHINA_GEODETIC_COORDINATE_SYSTEM_2000" in up) or ("D_CHINA_2000" in up)
    cm = 0.0
    m = re.search(r'CENTRAL_MERIDIAN",\s*(-?[\d.]+)', up)
    if m:
        try:
            cm = float(m.group(1))
        except Exception:
            cm = 0.0
    zone = None
    m = re.search(r'FALSE_EASTING",\s*(-?[\d.]+)', up)
    if m:
        try:
            fe = abs(float(m.group(1)))
            if fe > 1e6:
                zone = int(round((fe - 500000.0) / 1e6))
        except Exception:
            zone = None
    if zone is None and cm:
        z = int(round(cm / 3.0))
        if 1 <= z <= 60:
            zone = z
    name = ""
    m = re.match(r'\s*PROJCS\["([^"]+)"', text)
    if m:
        name = m.group(1)
    else:
        m = re.match(r'\s*GEOGCS\["([^"]+)"', text)
        if m:
            name = m.group(1)
    return (is_proj, is_2000, zone, name, cm)


# ============================ 核心转换 ============================
def convert(in_shp, out_txt, zone_ui=None, point_rule=u"默认规则", unit=u"国土资源部", date_s=None,
            tol=1.0, allow_diff=False):
    """返回 (ok, out_path, errors, warnings, count)"""
    errors = []
    warnings = []
    areas = []
    if date_s is None:
        date_s = datetime.date.today().strftime("%Y-%m-%d")

    # --- 坐标系（优先读 .prj 文本，判定口径与桌面版 exe 完全一致；读不到再退回 arcpy）---
    desc = arcpy.Describe(in_shp)
    cat = getattr(desc, "catalogPath", in_shp) or in_shp
    info = read_prj_info(cat)
    if info is None:
        try:
            _sr = desc.spatialReference
            _nm = _sr.name or ""
            is_projected = (_sr.type == "Projected")
            prj_zone = zone_from_sr(_sr)
            cm = 0.0
        except Exception:
            _nm = ""
            is_projected = False
            prj_zone = None
            cm = 0.0
        if not _nm or _nm == "Unknown":
            errors.append(u"缺 .prj 投影文件，无法确认坐标系（请先用“定义投影”工具定义 CGCS2000 3 度带）")
            return False, "", errors, warnings, 0
        sr_name = _nm
        is_2000 = ("CGCS2000" in _nm.upper())
    else:
        is_projected, is_2000, prj_zone, sr_name, cm = info
    up = (sr_name or "").upper()
    if not is_2000:
        errors.append(u"坐标系不是 2000国家大地坐标系（当前为：%s），已停止" % (sr_name or u"未知"))
        return False, "", errors, warnings, 0
    if is_projected:
        if ("6_DEGREE" in up) or ("6 DEGREE" in up) or (cm and abs(cm % 3.0) > 1e-6):
            errors.append(u"当前不是 3 度带（%s，中央经线 %.1f°），本工具只支持 3 度带" % (sr_name, cm))
            return False, "", errors, warnings, 0
        if not (("3_DEGREE" in up) or ("3 DEGREE" in up) or ("GK" in up) or cm):
            errors.append(u"无法确认是高斯 3 度带（当前为：%s）" % sr_name)
            return False, "", errors, warnings, 0

    # --- 字段映射 ---
    flds = arcpy.ListFields(in_shp)
    actual = {}
    for f in flds:
        actual[f.name.upper()] = f.name
    shp_dir = os.path.dirname(os.path.abspath(desc.catalogPath))
    mapping, used_ini = load_mapping(os.path.join(shp_dir, INI_NAME))
    if used_ini:
        warnings.append(u"已使用字段映射：%s" % used_ini)

    cols = {}
    for k in FIELD_NAMES:
        nm = mapping.get(k) or k
        if nm.upper() in actual:
            cols[k] = actual[nm.upper()]
    miss = [k for k in FIELD_NAMES if k not in cols and k not in ("BZ", "PDJB")]
    if miss:
        errors.append(u"dbf 中找不到映射字段：%s（可在 shp 同目录的 %s 里改映射）" %
                      (u"、".join(u"%s->%s" % (k, mapping.get(k) or k) for k in miss), INI_NAME))
        return False, "", errors, warnings, 0
    if "PDJB" not in cols:
        warnings.append(u"dbf 中没有坡度级别字段，全部按 1 处理")

    # --- 读要素 ---
    read_cols = [cols[k] for k in FIELD_NAMES if k in cols]
    cursor_cols = read_cols + ["SHAPE@JSON", "OID@"]
    meta = {}
    for f in flds:
        try:
            meta[f.name] = (f.type, f.scale or 0, f.length or 0)
        except Exception:
            meta[f.name] = ("String", 0, 0)

    def val_text(v, fname):
        """按字段类型还原 dbf 里的文本形式：数值按字段小数位补零，保住 3.40 这种写法"""
        if v is None:
            return u""
        ftype, fscale, flen = meta.get(fname, ("String", 0, 0))
        if ftype in ("Double", "Single", "Integer", "SmallInteger"):
            try:
                if fscale and fscale > 0:
                    return fmt(float(v), fscale)
                return str(int(round(float(v))))
            except Exception:
                return (u"%s" % v).strip()
        return (u"%s" % v).strip()

    recs = []
    with arcpy.da.SearchCursor(in_shp, cursor_cols) as cur:
        for row in cur:
            vals = {}
            for i, k in enumerate([k for k in FIELD_NAMES if k in cols]):
                vals[k] = val_text(row[i], cols[k])
            shape_json = row[len(read_cols)]
            oid = row[len(read_cols) + 1]
            recs.append((oid, vals, shape_json))
    if not recs:
        errors.append(u"输入要素里没有任何面要素")
        return False, "", errors, warnings, 0

    # --- 带号 ---
    geom_zone = None
    geo_lon = None
    for _oid, _v, sj in recs:
        for r in rings_from_json(sj):
            for p in r:
                if is_projected and abs(p[0]) >= 1e6:
                    geom_zone = int(abs(p[0]) // 1e6)
                    break
                if (not is_projected) and geo_lon is None:
                    geo_lon = p[0]
            if geom_zone is not None:
                break
        if geom_zone is not None:
            break

    if not is_projected:
        auto_geo = None
        if geo_lon is not None and 73.0 <= geo_lon <= 135.0:
            auto_geo = int(geo_lon / 3.0) + 1
        zone = zone_ui or auto_geo
        if zone_ui and auto_geo and zone_ui != auto_geo:
            warnings.append(u"指定带号 %d 与经度推算的 %d 带不一致，已按指定带号投影输出" % (zone_ui, auto_geo))
    else:
        zone = zone_ui or geom_zone or prj_zone
        if zone_ui and geom_zone and zone_ui != geom_zone:
            warnings.append(u"指定带号 %d 与坐标前缀 %d 带不一致，X 前缀已按 %d 带重写" % (zone_ui, geom_zone, zone_ui))
        elif geom_zone and prj_zone and geom_zone != prj_zone:
            warnings.append(u".prj 声明 %d 带，但坐标实为 %d 带，已按坐标的 %d 带输出" % (prj_zone, geom_zone, geom_zone))
        elif zone_ui and prj_zone and zone_ui != prj_zone:
            warnings.append(u"指定带号 %d 与 .prj 的 %d 带不一致，已按指定带号输出" % (zone_ui, prj_zone))
    if zone is None:
        errors.append(u"无法自动识别带号，请手工填写带号后重试")
        return False, "", errors, warnings, 0
    zone = int(zone)

    # --- 逐要素 ---
    body = []
    for idx, (oid, vals, sj) in enumerate(recs):
        label = vals.get("TBBH", "") or (u"第%d个要素" % (idx + 1))

        for k in REQUIRED:
            if not vals.get(k, ""):
                errors.append(u"%s：必填字段【%s(%s)】为空" % (label, FIELD_CN_D[k], k))
        if not vals.get("PDJB", ""):
            vals["PDJB"] = "1"
            warnings.append(u"%s：坡度级别为空，已按 1 处理" % label)
        else:
            try:
                pj = int(float(vals["PDJB"]))
                if pj < 1 or pj > 5:
                    errors.append(u"%s：坡度级别=%s，不在 1~5 之间" % (label, vals["PDJB"]))
            except Exception:
                errors.append(u"%s：坡度级别=%s 不是数字" % (label, vals["PDJB"]))

        tb = vals.get("TBBH", "")
        if tb and len(tb) != 21:
            warnings.append(u"%s：图斑编号长度 %d 位，不是规范 21 位" % (label, len(tb)))
        elif tb and not re.match(r"^[A-Za-z]\d{20}$", tb):
            warnings.append(u"%s：图斑编号格式异常（应为 1 位字母 + 20 位数字）" % label)

        if vals.get("DLMC") and vals["DLMC"] not in (u"水田", u"水浇地", u"旱地"):
            warnings.append(u"%s：地类为“%s”，不是水田/水浇地/旱地" % (label, vals["DLMC"]))

        if "." in vals.get("TBMJ", "") and len(vals["TBMJ"].split(".")[1]) > 4:
            warnings.append(u"%s：图斑面积 %s 小数位超过 4 位" % (label, vals["TBMJ"]))

        # 几何
        raw_rings = rings_from_json(sj)
        if not raw_rings:
            errors.append(u"%s：图形为空（Null Shape）" % label)
            continue

        if not is_projected:
            def to_xy(pt, _z=zone):
                x, y = pt
                if x >= 1e6:
                    x = x % 1e6
                return gk_forward(y, x, _z)
        else:
            def to_xy(pt, _z=zone, _ui=zone_ui):
                x, y = pt
                if x >= 1e6 and _ui and int(x // 1e6) != _ui:
                    x = x % 1e6 + _ui * 1e6
                elif x < 1e6:
                    x = x + _z * 1e6
                return x, y

        norm_rings = []
        for r in raw_rings:
            r2 = close_ring([to_xy(p) for p in r])
            if len(r2) < 4:
                errors.append(u"%s：存在顶点少于 3 个的环" % label)
                continue
            if self_intersect(r2):
                errors.append(u"%s：存在自相交的环" % label)
                continue
            norm_rings.append(r2)
        if not norm_rings:
            continue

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
            errors.append(u"%s：外环 %d 个，属多部件图斑，暂不支持（请先用“多部件至单部件”拆分）" %
                          (label, len(outers)))
            continue
        if not outers:
            errors.append(u"%s：环的包含关系无法判定（无最外层环）" % label)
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
            errors.append(u"%s：存在洞中岛（嵌套超过 2 层），暂不支持" % label)
            continue

        for i in range(n_r):
            want_cw = (depth[i] % 2 == 0)
            if (signed_area(norm_rings[i]) < 0) != want_cw:
                warnings.append(u"%s：环方向与包含关系不一致，已按“外环顺时针/洞逆时针”规整" % label)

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

        # 洞按质心（先东后北）排序，保证不同软件/不同轮次导出的洞序号稳定一致
        def _cx(r):
            n = len(r) - 1
            if n <= 0:
                return 0.0
            return sum([p[0] for p in r[:n]]) / n

        def _cy(r):
            n = len(r) - 1
            if n <= 0:
                return 0.0
            return sum([p[1] for p in r[:n]]) / n

        holes.sort(key=lambda r: (round(_cx(r), 3), round(_cy(r), 3)))

        geo = abs(signed_area(outer))
        for h in holes:
            geo -= abs(signed_area(h))
        geo_ha = geo / 10000.0

        try:
            mj = float(vals.get("TBMJ", ""))
        except Exception:
            errors.append(u"%s：图斑面积 %s 不是数字" % (label, vals.get("TBMJ", "")))
            continue

        if mj > 0:
            diff = abs(mj - geo_ha) / mj * 100.0
            if diff > tol and not allow_diff:
                areas.append(u"%s：TBMJ=%s，几何净面积=%.4f，差 %.2f%%（阈值 %.2f%%）" %
                             (label, vals.get("TBMJ", ""), geo_ha, diff, tol))

        short = 0
        for r in [outer] + holes:
            for i in range(len(r) - 1):
                dx = r[i + 1][0] - r[i][0]
                dy = r[i + 1][1] - r[i][1]
                if math.hypot(dx, dy) < 0.001:
                    short += 1
        if short:
            warnings.append(u"%s：存在 %d 处间距小于 0.001 米的重复点/极短边" % (label, short))

        total = len(outer) + sum([len(h) for h in holes])
        if total > 999:
            warnings.append(u"%s：点数 %d 超过 999，点号将变成 4 位" % (label, total))

        lines = []
        if not point_rule.startswith(u"连续编号"):
            # 默认规则：点号跨环连续递增，但每环最后一行（闭合点）用本环首点的编号
            seq = 0
            for pi, r in enumerate([outer] + holes, start=1):
                closed = len(r) >= 2 and r[0] == r[-1]
                first_no = seq + 1
                for k in range(len(r)):
                    pt = r[k]
                    if closed and k == len(r) - 1:
                        no = "J%03d" % first_no
                    else:
                        seq += 1
                        no = "J%03d" % seq
                    lines.append("%s,%d,%s,%s" % (no, pi, fmt(pt[1], 3), fmt(pt[0], 3)))
        else:
            seq = 0
            for pi, r in enumerate([outer] + holes, start=1):
                for pt in r:
                    seq += 1
                    lines.append("J%03d,%d,%s,%s" % (seq, pi, fmt(pt[1], 3), fmt(pt[0], 3)))

        head = "%d,%s,%s,地块%d,%s,%s,面,,%s,%s,%s,%s,@" % (
            total, fmt(mj, 4), tb, idx + 1, vals.get("SJNF", ""), trim_num(vals.get("PDJB", "")),
            vals.get("DLYT", ""), vals.get("BZ", "").replace(",", u"，"),
            vals.get("DLMC", ""), vals.get("GDZL", ""))
        body.append(head)
        body.extend(lines)

    if areas:
        errors.append(u"面积与几何净面积相差超过阈值，已停止（如需强行输出，勾选“面积超阈值仍继续输出”）：")
        for a in areas:
            errors.append(u"  " + a)
    if errors:
        return False, "", errors, warnings, len(recs)

    header = [
        "[属性描述]",
        "格式版本号=",
        "数据产生单位=%s" % unit,
        "数据产生日期=%s" % date_s,
        "坐标系=2000国家大地坐标系",
        "几度分带=3",
        "投影类型=高斯克吕格",
        "计量单位=米",
        "带号=%d" % zone,
        "精度=0.001",
        "转换参数=0,0,0,0,0,0,0",
        "[地块坐标]",
    ]

    final_path = out_txt
    if not final_path.lower().endswith(".txt"):
        final_path += ".txt"
    if os.path.exists(final_path):
        stem, ext = os.path.splitext(final_path)
        k = 1
        while os.path.exists("%s_%d%s" % (stem, k, ext)):
            k += 1
        final_path = "%s_%d%s" % (stem, k, ext)
        warnings.append(u"输出文件已存在，已另存为：%s" % final_path)

    txt = u"\r\n".join(header + body) + u"\r\n"
    out_dir = os.path.dirname(os.path.abspath(final_path))
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    fp = open(final_path, "wb")
    try:
        fp.write(txt.encode("gbk", "replace"))
    finally:
        fp.close()
    return True, final_path, errors, warnings, len(recs)


TXT_FIELDS = [
    ("TBBH", "TEXT", 21, 0),
    ("TBMJ", "DOUBLE", 19, 4),
    ("SJNF", "TEXT", 4, 0),
    ("PDJB", "LONG", 1, 0),
    ("DLYT", "TEXT", 20, 0),
    ("DLMC", "TEXT", 10, 0),
    ("GDZL", "DOUBLE", 5, 2),
    ("BZ", "TEXT", 50, 0),
]


# ============================ txt 解析 ============================
def decode_text(path):
    fp = open(path, "rb")
    try:
        raw = fp.read()
    finally:
        fp.close()
    for enc in ("utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    raise ValueError(u"文件编码无法识别，请另存为 ANSI 或 UTF-8 后重试")


def parse_coord_txt(path):
    """返回 (表头字典, 地块列表)；地块含 rings/seqs 与 8 个字段值"""
    text = decode_text(path)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    header = {}
    feats = []
    cur = None
    in_body = False
    in_note = False
    for line in text.split("\n"):
        s = line.strip().strip(u"\ufeff").strip()
        if in_note:
            if u"】" in s:
                in_note = False
            continue
        if not s:
            continue
        if s.startswith("["):
            in_body = (u"地块坐标" in s)
            continue
        if not in_body:
            if "=" in s:
                k, v = s.split("=", 1)
                header[k.strip()] = v.strip()
            continue
        if s.startswith(u"【"):
            if u"】" not in s:
                in_note = True
            continue
        parts = s.split(",")
        if parts[0].strip().upper().startswith("J") and len(parts) >= 4:
            try:
                seq = int(parts[1])
                y = float(parts[2])
                x = float(parts[3])
            except Exception:
                raise ValueError(u"坐标行无法解析：%s" % s)
            if cur is None:
                raise ValueError(u"坐标行出现在表头之前：%s" % s)
            cur["_pts"].append((seq, (x, y)))
            continue
        if len(parts) < 12:
            raise ValueError(u"表头行字段不足 12 列：%s" % s)
        cur = {
            "npts": parts[0].strip(), "TBMJ": parts[1].strip(), "TBBH": parts[2].strip(),
            "name": parts[3].strip(), "SJNF": parts[4].strip(), "PDJB": parts[5].strip(),
            "geom": parts[6].strip(), "_pts": [],
            "DLYT": parts[8].strip(), "BZ": parts[9].strip(),
            "DLMC": parts[10].strip(), "GDZL": parts[11].strip(),
        }
        feats.append(cur)

    for f in feats:
        groups = []
        index = {}
        for seq, pt in f["_pts"]:
            if seq not in index:
                index[seq] = []
                groups.append((seq, index[seq]))
            index[seq].append(pt)
        f["seqs"] = [g[0] for g in groups]
        f["rings"] = [close_ring(g[1]) for g in groups]
        del f["_pts"]
    return header, feats


def zone_from_coords(feats):
    xs = []
    for f in feats:
        for r in f["rings"]:
            for p in r:
                if abs(p[0]) >= 1e6:
                    xs.append(int(abs(p[0]) // 1e6))
    if not xs:
        return 0
    best = {}
    for x in xs:
        best[x] = best.get(x, 0) + 1
    return max(best.items(), key=lambda kv: kv[1])[0]


def make_sr(zone):
    name = "CGCS2000_3_Degree_GK_Zone_%d" % zone
    try:
        sr = arcpy.SpatialReference(name)
        if sr and sr.name:
            return sr
    except Exception:
        pass
    fe = 500000.0 + zone * 1000000
    cm = zone * 3.0
    wkt = (
        'PROJCS["CGCS2000_3_Degree_GK_Zone_%d",GEOGCS["GCS_China_Geodetic_Coordinate_System_2000",'
        'DATUM["D_China_2000",SPHEROID["CGCS2000",6378137.0,298.257222101]],'
        'PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]],'
        'PROJECTION["Gauss_Kruger"],PARAMETER["False_Easting",%.1f],'
        'PARAMETER["False_Northing",0.0],PARAMETER["Central_Meridian",%.1f],'
        'PARAMETER["Scale_Factor",1.0],PARAMETER["Latitude_Of_Origin",0.0],'
        'UNIT["Meter",1.0]]' % (zone, fe, cm))
    return arcpy.SpatialReference(text=wkt)


# ============================ 核心 ============================
def txt_to_shp(in_txt, out_shp, zone_ui=None):
    """返回 (ok, out_path, errors, warnings, count)"""
    errors = []
    warnings = []

    try:
        header, feats = parse_coord_txt(in_txt)
    except Exception:
        import sys
        return False, "", [u"解析失败：%s" % sys.exc_info()[1]], warnings, 0
    if not feats:
        return False, "", [u"没有解析到任何地块（[地块坐标] 之后没有表头行）"], warnings, 0

    head_zone = 0
    try:
        head_zone = int(float(header.get(u"带号", "") or 0))
    except Exception:
        head_zone = 0
    prefix_zone = zone_from_coords(feats)

    zone = zone_ui or prefix_zone or head_zone
    if not zone:
        return False, "", [u"无法确定带号：txt 表头没有带号，坐标也没带前缀，请手工填写"], warnings, 0
    zone = int(zone)
    if not zone_ui:
        if prefix_zone and head_zone and prefix_zone != head_zone:
            warnings.append(u"表头带号 %d 与坐标前缀 %d 带不一致，已按坐标的 %d 带生成 .prj" %
                            (head_zone, prefix_zone, prefix_zone))
        elif prefix_zone and not head_zone:
            warnings.append(u"表头无带号，已按坐标前缀的 %d 带生成 .prj" % prefix_zone)
    elif prefix_zone and zone_ui != prefix_zone:
        warnings.append(u"指定带号 %d 与坐标前缀 %d 带不一致，已按指定带号生成 .prj（坐标未改）" %
                        (zone_ui, prefix_zone))

    # 输出位置
    out_shp = out_shp if out_shp.lower().endswith(".shp") else out_shp + ".shp"
    out_dir = os.path.dirname(os.path.abspath(out_shp))
    out_name = os.path.splitext(os.path.basename(out_shp))[0]
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    if arcpy.Exists(out_shp):
        if arcpy.env.overwriteOutput:
            arcpy.Delete_management(out_shp)
        else:
            return False, "", [u"输出已存在：%s（可勾选“覆盖同名结果”或换个名字）" % out_shp], warnings, 0

    sr = make_sr(zone)
    arcpy.CreateFeatureclass_management(out_dir, out_name, "POLYGON", "", "DISABLED",
                                        "DISABLED", sr)
    target = os.path.join(out_dir, out_name + ".shp")
    if not arcpy.Exists(target):
        target = out_shp

    for (nm, ftype, flen, fdec) in TXT_FIELDS:
        if ftype == "TEXT":
            arcpy.AddField_management(target, nm, "TEXT", field_alias=nm, field_length=flen)
        elif ftype == "LONG":
            arcpy.AddField_management(target, nm, "LONG", field_alias=nm)
        else:
            arcpy.AddField_management(target, nm, "DOUBLE", field_alias=nm,
                                      field_precision=flen, field_scale=fdec)

    rows = []
    for f in feats:
        label = f.get("TBBH") or f.get("name") or u"未知地块"
        rings = f["rings"]
        seqs = f["seqs"]
        if not rings:
            errors.append(u"%s：没有坐标行" % label)
            continue
        n_first = len([s for s in seqs if s == 1])
        if n_first > 1:
            errors.append(u"%s：出现 %d 个序号 1，属多部件地块，暂不支持" % (label, n_first))
            continue
        outers, holes = [], []
        for r, sq in zip(rings, seqs):
            if len(r) < 4:
                errors.append(u"%s：序号 %d 的环顶点少于 3 个" % (label, sq))
                continue
            if sq == 1:
                outers.append(r)
            else:
                holes.append(r)
        if not outers:
            errors.append(u"%s：没有序号 1 的外环" % label)
            continue

        outer = outers[0]
        if signed_area(outer) > 0:
            outer = reverse_keep_start(outer)
        hs = []
        for h in holes:
            if signed_area(h) < 0:
                h = reverse_keep_start(h)
            if not point_in_ring(h[0], outer):
                warnings.append(u"%s：有一个洞不在外环内，按独立环写入" % label)
            hs.append(h)

        parts = []
        for r in [outer] + hs:
            arr = arcpy.Array()
            for p in r:
                arr.add(arcpy.Point(p[0], p[1]))
            parts.append(arr)

        try:
            pj = int(float(f.get("PDJB") or 1))
        except Exception:
            pj = 1
        try:
            gdzl = float(f.get("GDZL") or 0)
        except Exception:
            gdzl = None
        try:
            tbmj = float(f.get("TBMJ") or 0)
        except Exception:
            tbmj = None

        rows.append((f.get("TBBH") or "", tbmj, f.get("SJNF") or "", pj,
                     f.get("DLYT") or "", f.get("DLMC") or "", gdzl, f.get("BZ") or "",
                     arcpy.Polygon(arcpy.Array(parts), sr)))

    if errors:
        return False, "", errors, warnings, 0

    cols = ["TBBH", "TBMJ", "SJNF", "PDJB", "DLYT", "DLMC", "GDZL", "BZ", "SHAPE@"]
    with arcpy.da.InsertCursor(target, cols) as cur:
        for r in rows:
            cur.insertRow(r)

    return True, target, errors, warnings, len(rows)


# ============================ 工具箱 ============================
class Toolbox(object):
    def __init__(self):
        self.label = u"坐标转换工具箱"
        self.alias = "coordconv"
        self.description = u"补充耕地地块坐标 txt 与 shp 双向转换：SHP->TXT、TXT->SHP"
        self.tools = [ShpToTxt, TxtToShp]


class ShpToTxt(object):
    def __init__(self):
        self.label = u"SHP -> 地块坐标TXT"
        self.description = u"面 shp 导成省级核查系统要的坐标 txt（ANSI 编码、CRLF 换行）"
        self.canRunInBackground = False

    def getParameterInfo(self):
        p_in = arcpy.Parameter(
            displayName=u"输入面要素(shp)", name="in_shp", datatype="DEFeatureClass",
            parameterType="Required", direction="Input")
        p_in.filter.list = ["Polygon"]

        p_out = arcpy.Parameter(
            displayName=u"输出坐标TXT", name="out_txt", datatype="DEFile",
            parameterType="Required", direction="Output")
        p_out.filter.list = ["txt"]

        p_zone = arcpy.Parameter(
            displayName=u"带号（留空=自动识别）", name="zone", datatype="GPLong",
            parameterType="Optional", direction="Input")

        p_rule = arcpy.Parameter(
            displayName=u"点号规则", name="point_rule", datatype="GPString",
            parameterType="Optional", direction="Input")
        p_rule.filter.list = [u"默认规则", u"连续编号（闭合点用顺序号）"]
        p_rule.value = u"默认规则"

        p_unit = arcpy.Parameter(
            displayName=u"数据产生单位", name="unit", datatype="GPString",
            parameterType="Optional", direction="Input")
        p_unit.value = u"国土资源部"

        p_date = arcpy.Parameter(
            displayName=u"数据产生日期", name="date_s", datatype="GPString",
            parameterType="Optional", direction="Input")
        p_date.value = datetime.date.today().strftime("%Y-%m-%d")

        p_tol = arcpy.Parameter(
            displayName=u"面积差异阈值(%)", name="tol", datatype="GPDouble",
            parameterType="Optional", direction="Input")
        p_tol.value = 1.0

        p_allow = arcpy.Parameter(
            displayName=u"面积超阈值仍继续输出", name="allow_diff", datatype="GPBoolean",
            parameterType="Optional", direction="Input")
        p_allow.value = False

        return [p_in, p_out, p_zone, p_rule, p_unit, p_date, p_tol, p_allow]

    def isLicensed(self):
        return True

    def updateParameters(self, parameters):
        return

    def updateMessages(self, parameters):
        p_in = parameters[0]
        if p_in.value and not p_in.hasBeenValidated:
            pass
        return

    def execute(self, parameters, messages):
        in_shp = parameters[0].valueAsText
        out_txt = parameters[1].valueAsText
        zone_ui = parameters[2].value
        point_rule = parameters[3].valueAsText or u"默认规则"
        unit = parameters[4].valueAsText or u"国土资源部"
        date_s = parameters[5].valueAsText or datetime.date.today().strftime("%Y-%m-%d")
        tol = parameters[6].value
        if tol is None:
            tol = 1.0
        allow = bool(parameters[7].value)

        if zone_ui in ("", None):
            zone_ui = None
        else:
            zone_ui = int(zone_ui)

        arcpy.AddMessage(u"开始转换：%s" % in_shp)
        ok, out_path, errors, warnings, count = convert(
            in_shp, out_txt, zone_ui=zone_ui, point_rule=point_rule, unit=unit, date_s=date_s,
            tol=float(tol), allow_diff=allow)

        for w in warnings:
            arcpy.AddWarning(w)

        if not ok:
            for e in errors:
                arcpy.AddError(e)
            raise arcpy.ExecuteError

        arcpy.AddMessage(u"共导出 %d 个图斑 -> %s" % (count, out_path))
        arcpy.SetParameterAsText(1, out_path)
        if warnings:
            arcpy.AddWarning(u"有 %d 条警告，请核对日志" % len(warnings))
        else:
            arcpy.AddMessage(u"无警告，0 拦截")


class TxtToShp(object):
    def __init__(self):
        self.label = u"地块坐标TXT -> SHP模板"
        self.description = u"把 txt 还原成模板 shp（含洞、8 字段、38/39/40 带 .prj）"
        self.canRunInBackground = False

    def getParameterInfo(self):
        p_in = arcpy.Parameter(
            displayName=u"输入坐标TXT", name="in_txt", datatype="DEFile",
            parameterType="Required", direction="Input")
        p_in.filter.list = ["txt"]

        p_out = arcpy.Parameter(
            displayName=u"输出SHP", name="out_shp", datatype="DEFeatureClass",
            parameterType="Required", direction="Output")

        p_zone = arcpy.Parameter(
            displayName=u"带号（留空=自动识别）", name="zone", datatype="GPLong",
            parameterType="Optional", direction="Input")

        return [p_in, p_out, p_zone]

    def isLicensed(self):
        return True

    def updateParameters(self, parameters):
        return

    def updateMessages(self, parameters):
        return

    def execute(self, parameters, messages):
        in_txt = parameters[0].valueAsText
        out_shp = parameters[1].valueAsText
        zone_ui = parameters[2].value
        if zone_ui in ("", None):
            zone_ui = None
        else:
            zone_ui = int(zone_ui)

        arcpy.AddMessage(u"开始还原：%s" % in_txt)
        ok, out_path, errors, warnings, count = txt_to_shp(in_txt, out_shp, zone_ui)
        for w in warnings:
            arcpy.AddWarning(w)
        if not ok:
            for e in errors:
                arcpy.AddError(e)
            raise arcpy.ExecuteError

        # 轻微几何瑕疵自动修一下（不改坐标，只处理自相交等）
        try:
            arcpy.RepairGeometry_management(out_path)
        except Exception:
            pass
        arcpy.AddMessage(u"共还原 %d 个地块 -> %s" % (count, out_path))
        arcpy.SetParameterAsText(1, out_path)

