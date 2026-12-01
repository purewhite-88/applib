"""
控件树归一化 / 命中判定 / 定位符生成

两个平台的上游格式完全不同：

- 安卓：``u2.dump_hierarchy()`` 返回 XML，坐标在 ``bounds="[x1,y1][x2,y2]"``，单位是像素
- iOS：``wda.source(format='json')`` 返回嵌套 json，坐标在 ``rect``，单位是点（point）

这里统一成同一种扁平结构，前端和拾取逻辑就不需要区分平台：

    {"i": 序号, "p": 父序号, "d": 深度, "cls": 类名, "text": 文案,
     "rid": 资源 id, "desc": content-desc, "label":, "name":, "value":,
     "clickable": bool, "rect": [x, y, w, h], "kids": [子序号]}

``rect`` 的单位跟交互坐标一致（安卓像素 / iOS 点），截图是像素，换算是 Session 的事。
"""
import re
import xml.etree.ElementTree as ET

_BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


def _rect_from_bounds(text):
    m = _BOUNDS_RE.match(text or "")
    if not m:
        return [0, 0, 0, 0]
    x1, y1, x2, y2 = (int(v) for v in m.groups())
    return [x1, y1, max(0, x2 - x1), max(0, y2 - y1)]


def _node(i, parent, depth, cls, rect, **kw):
    n = {
        "i": i, "p": parent, "d": depth, "cls": cls or "",
        "text": kw.get("text") or "", "rid": kw.get("rid") or "",
        "desc": kw.get("desc") or "", "label": kw.get("label") or "",
        "name": kw.get("name") or "", "value": kw.get("value") or "",
        "clickable": bool(kw.get("clickable")),
        "rect": rect, "kids": [],
    }
    return n


# ---------- 解析 ----------
def parse_android(xml_text):
    """安卓 XML → 扁平节点列表（顺序即先序，父节点一定在子节点前面）"""
    nodes = []
    try:
        root = ET.fromstring(xml_text)
    except Exception:
        return nodes

    def walk(elem, parent, depth):
        i = len(nodes)
        n = _node(
            i, parent, depth,
            elem.get("class"),
            _rect_from_bounds(elem.get("bounds")),
            text=elem.get("text"),
            rid=elem.get("resource-id"),
            desc=elem.get("content-desc"),
            clickable=elem.get("clickable") == "true",
        )
        nodes.append(n)
        if parent >= 0:
            nodes[parent]["kids"].append(i)
        for child in elem:
            walk(child, i, depth + 1)

    if root.tag == "hierarchy":            # 这层是 dump 的包装，不是真实控件
        for child in root:
            walk(child, -1, 0)
    else:
        walk(root, -1, 0)
    return nodes


def parse_ios(json_text):
    """WDA 的 json 源码（字符串或已解析的 dict）→ 扁平节点列表"""
    import json

    obj = json_text
    if isinstance(obj, (str, bytes)):
        try:
            obj = json.loads(obj)
        except Exception:
            return []
    nodes = []

    def walk(el, parent, depth):
        if not isinstance(el, dict):
            return
        i = len(nodes)
        rect = el.get("rect") or {}
        value = el.get("value")
        if not isinstance(value, str):
            value = "" if value is None else str(value)
        n = _node(
            i, parent, depth,
            el.get("type"),
            [int(rect.get("x", 0)), int(rect.get("y", 0)),
             int(rect.get("width", 0)), int(rect.get("height", 0))],
            label=el.get("label"), name=el.get("name"), value=value,
        )
        nodes.append(n)
        if parent >= 0:
            nodes[parent]["kids"].append(i)
        for child in (el.get("children") or []):
            walk(child, i, depth + 1)

    walk(obj, -1, 0)
    return nodes


# ---------- 拾取 ----------
def hit_test(nodes, x, y):
    """
    取"包含该点且面积最小"的节点

    只按面积会让最外层的容器和真正的小控件混在一起，所以面积相同时取更深的那个
    （叶子优先），这正是用户点一下想要的结果。
    """
    best = None
    best_key = None
    for n in nodes:
        nx, ny, nw, nh = n["rect"]
        if nw <= 0 or nh <= 0:
            continue
        if not (nx <= x <= nx + nw and ny <= y <= ny + nh):
            continue
        key = (nw * nh, -n["d"])
        if best_key is None or key < best_key:
            best, best_key = n, key
    return best


# ---------- xpath ----------
def _siblings_same(nodes, idx):
    n = nodes[idx]
    p = n["p"]
    sibs = nodes[p]["kids"] if p >= 0 else [k for k in range(len(nodes)) if nodes[k]["p"] < 0]
    same = [k for k in sibs if nodes[k]["cls"] == n["cls"]]
    return same.index(idx) + 1, len(same)


def xpath_android(nodes, idx):
    """
    ``(//android.widget.ImageView)[5]`` 这种「同类第几个」

    安卓没有 iOS 那种必须逐层写的限制，绝对路径动辄十几层、还跟着列表滚动一起变，
    既难读也脆。用"全树同类节点的第 n 个"更短，语义也更稳。
    """
    cls = nodes[idx]["cls"] or "*"
    same = [k for k, n in enumerate(nodes) if (n["cls"] or "*") == cls]
    if len(same) == 1:
        return f"//{cls}"
    return f"(//{cls})[{same.index(idx) + 1}]"


def xpath_ios(nodes, idx):
    """``//Window[1]/Other[2]/Button[1]`` 形式（WDA 只认这种短类名路径）"""
    chain = []
    cur = idx
    while cur >= 0:
        n = nodes[cur]
        if n["cls"] and n["cls"] != "Application":
            pos, _ = _siblings_same(nodes, cur)
            chain.append(f'{n["cls"]}[{pos}]')
        cur = n["p"]
    return "//" + "/".join(reversed(chain)) or "//"


# ---------- 定位符 ----------
def _unique(nodes, field, value):
    return sum(1 for n in nodes if n.get(field) == value)


def candidates(nodes, idx, platform):
    """
    候选定位符，**顺序就是优先级**（``best()`` 取第一个唯一的）

    安卓：resource-id → 文案 → content-desc → 类名 → xpath
    iOS ：text → className → label/name（备选）→ xpath
         iOS 上 ``text`` 会同时匹配 label/name/value，最稳；xpath 只在前面的都不唯一时兜底。
    """
    n = nodes[idx]
    out = []

    def add(label, key, value, field=None):
        if not value:
            return
        if key == "xpath":
            # 绝对路径是按层级位置生成的，天然只指向一个节点，不用再数一遍
            ok = True
        elif platform == "ios" and key == "text":
            # iOS 的 text 会同时匹配 label/name/value，唯一性也得按这三者一起数，
            # 直接拿 "text" 字段去比会恒为 0（iOS 节点没有这个字段）
            ok = sum(1 for x in nodes
                     if value in (x.get("label"), x.get("name"), x.get("value"))) == 1
        else:
            ok = _unique(nodes, field or key, value) == 1
        out.append({"label": label, "key": key, "value": value, "unique": ok})

    if platform == "android":
        add("resource-id", "resourceId", n["rid"], "rid")
        add("文案", "text", n["text"], "text")
        add("content-desc", "description", n["desc"], "desc")
        add("类名", "className", n["cls"], "cls")
        add("xpath", "xpath", xpath_android(nodes, idx))
    else:
        # 容器类名（Other/Window/Application）当定位符没有意义，直接跳过
        cls = n["cls"] if n["cls"] not in ("Other", "Window", "Application") else ""
        text = n["label"] or n["name"] or n["value"]
        add("文案", "text", text)
        add("类名", "className", cls, "cls")
        # label/name 和上面的 text 同值时不再重复列一行
        for label, key, value, field in (("label", "label", n["label"], "label"),
                                         ("name", "name", n["name"], "name")):
            if value and value != text:
                add(label, key, value, field)
        add("xpath", "xpath", xpath_ios(nodes, idx))

    # 不做"唯一的排前面"：那会让永远为真的 xpath 蹿到第一个，
    # 优先级就是上面写死的顺序，由 best() 取"第一个唯一的"。
    return out


def best(cands):
    for c in cands:
        if c["unique"]:
            return c
    return cands[0] if cands else None


def elem_snippet(title, adr, ios):
    """生成可直接粘进页面模块的 Elem(...) 片段"""
    def fmt(pos):
        if not pos:
            return "('xpath', '//TODO'),   # ← 占位：在这个平台上再拾取一次"
        return f"({pos['key']!r}, {pos['value']!r}),"

    return (
        "Elem(\n"
        f"    title={title!r},\n"
        f"    android={fmt(adr)}\n"
        f"    ios={fmt(ios)}\n"
        ")"
    )


def looks_like_home(nodes, platform):
    """
    判断这棵树是不是"系统桌面"

    只有 iOS 需要这个判断：按 Home 之后 ``app_current()`` 仍然返回上一个 App 的
    bundleId，光看它分不清"连着 App"还是"已经回桌面"。桌面会出现
    ``name="Home screen icons"`` 这个容器，据此判定。

    安卓的 ``app_current()`` 在桌面时会如实返回 launcher 包名，不需要额外猜。
    """
    if platform != "ios":
        return False
    return any((n.get("name") or n.get("label")) == "Home screen icons" for n in nodes)


def locate(nodes, idx, platform):
    """
    一次拾取的完整结果

    ``adr`` / ``ios`` 只填当前平台的，另一边留 None（由 elem_snippet 写成占位），
    因为两边的定位方式不通用，跨平台硬套只会生成一个永远匹配不上的定位符。
    """
    n = nodes[idx]
    cands = candidates(nodes, idx, platform)
    chosen = best(cands)
    adr = chosen if platform == "android" else None
    ios = chosen if platform == "ios" else None
    label = n["text"] or n["label"] or n["name"] or n["desc"]
    title = (label or (n["cls"].split(".")[-1] if n["cls"] else "") or "元素")[:24]
    return {
        "node": n,
        "platform": platform,
        "candidates": cands,
        "chosen": chosen,
        "snippet": elem_snippet(title, adr, ios),
    }
