"""The UI as `uiautomator dump` reports it: parsing, finding elements, refs."""

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass, field

from .adb import CtlError

REDACTED = "(password)"

_CHAR_REFS = re.compile(r"(?:&#(?:x[0-9a-fA-F]+|[0-9]+);)+")
_NOT_XML = re.compile("[^\t\n\r\x20-퟿-�\U00010000-\U0010ffff]")


@dataclass(eq=False)
class Element:
    id: str  # the resource id without its package
    resource_id: str
    text: str
    desc: str
    class_name: str  # without its package
    package: str
    bounds: list  # [left, top, right, bottom]
    center: list
    enabled: bool
    clickable: bool
    checkable: bool
    checked: bool
    selected: bool
    focused: bool
    scrollable: bool
    password: bool
    # Length of what a password field shows, for clearing it. Never printed.
    raw_length: int = field(repr=False, default=0)
    # The placeholder an empty field is showing. Its `text` is then empty.
    hint: str = ""
    parent: "Element | None" = field(repr=False, default=None)
    ref: "str | None" = None


def _valid_refs(match):
    """A run of character references, rewritten so that an XML parser accepts it."""
    codes = [int(r[1:], 16) if r[0] == "x" else int(r) for r in re.findall(r"&#(x[0-9a-fA-F]+|[0-9]+);", match[0])]
    out = []
    i = 0
    while i < len(codes):
        code = codes[i]
        # Some Android versions write a character beyond U+FFFF as its two UTF-16 halves.
        if 0xD800 <= code < 0xDC00 and i + 1 < len(codes) and 0xDC00 <= codes[i + 1] < 0xE000:
            code = 0x10000 + ((code - 0xD800) << 10) + (codes[i + 1] - 0xDC00)
            i += 1
        i += 1
        if code > 0x10FFFF or _NOT_XML.match(chr(code)):
            code = 0xFFFD
        out.append(f"&#{code};")
    return "".join(out)


def _document(xml):
    """The XML itself: `uiautomator dump /dev/tty` writes a message after it."""
    start = xml.find("<hierarchy")
    if start < 0:
        raise CtlError(f"Not a UI dump: {xml.strip()[:200] or '(empty)'}")
    end = xml.rfind("</hierarchy>")
    if end > start:
        return xml[start : end + len("</hierarchy>")]
    empty = re.compile(r"<hierarchy\b[^<>]*/>").match(xml, start)
    if not empty:
        raise CtlError("Not a UI dump: it is cut short")
    return empty[0]


def parse_dump(xml, hints=()):
    """Parse the XML into elements in document order. `parent` links give the tree. `hints` names the nodes whose text
    in the XML is a placeholder, each as [package, class, resource id, bounds]."""
    showing_hint = {tuple(node) for node in hints}
    try:
        root = ET.fromstring(_CHAR_REFS.sub(_valid_refs, _NOT_XML.sub("�", _document(xml))))
    except ET.ParseError as err:
        raise CtlError(f"Not a UI dump: {err}") from None
    elements = []

    def walk(node, parent):
        for child in node:
            if child.tag != "node":
                walk(child, parent)
                continue
            a = child.attrib
            x1, y1, x2, y2 = ([int(n) for n in re.findall(r"-?\d+", a.get("bounds", ""))] + [0, 0, 0, 0])[:4]
            password = a.get("password") == "true"
            resource_id = a.get("resource-id", "")
            text, hint = a.get("text", ""), ""
            if tuple(a.get(name, "") for name in ("package", "class", "resource-id", "bounds")) in showing_hint:
                text, hint = "", text  # nothing is in the field
            element = Element(
                id=resource_id[resource_id.find("/") + 1 :],
                resource_id=resource_id,
                text=REDACTED if password and text else text,
                desc=a.get("content-desc", ""),
                class_name=a.get("class", "").split(".")[-1],
                package=a.get("package", ""),
                bounds=[x1, y1, x2, y2],
                center=[(x1 + x2) // 2, (y1 + y2) // 2],
                enabled=a.get("enabled") != "false",
                clickable=a.get("clickable") == "true",
                checkable=a.get("checkable") == "true",
                checked=a.get("checked") == "true",
                selected=a.get("selected") == "true",
                focused=a.get("focused") == "true",
                scrollable=a.get("scrollable") == "true",
                password=password,
                raw_length=len(text),
                hint=hint,
                parent=parent,
            )
            elements.append(element)
            walk(child, element)

    walk(root, None)
    return elements


def _visible(e):
    return e.bounds[2] > e.bounds[0] and e.bounds[3] > e.bounds[1]


def _interesting(e):
    return _visible(e) and bool(e.id or e.text or e.desc or e.hint or e.clickable or e.checkable or e.scrollable)


def _editable(e):
    return bool(re.search(r"EditText|AutoCompleteTextView", e.class_name))


def is_ref(value):
    return bool(re.fullmatch(r"e[0-9]+", value))


def describe_element(e):
    """The compact, printable form of an element."""
    named = (("ref", e.ref), ("id", e.id), ("text", e.text), ("hint", e.hint), ("desc", e.desc))
    out = {key: value for key, value in named if value}
    out["class"] = e.class_name
    flags = [f for f in ("clickable", "checkable", "checked", "selected", "focused", "scrollable") if getattr(e, f)]
    if not e.enabled:
        flags.append("disabled")
    if _editable(e):
        flags.append("editable")
    if flags:
        out["flags"] = flags
    out["center"] = e.center
    out["bounds"] = e.bounds
    return out


def is_element(target):
    """An element, or its printed form (which, unlike other targets, has bounds)."""
    return isinstance(target, Element) or (isinstance(target, Mapping) and "bounds" in target)


def ref_of(element):
    return element.ref if isinstance(element, Element) else element.get("ref")


def signature(element):
    """What makes a ref still point at the same thing. The printed form leaves empty fields out."""
    e = describe_element(element) if isinstance(element, Element) else element
    parts = [e.get("id") or "", e.get("class"), e.get("text") or "", e.get("desc") or "", list(e["bounds"])]
    if e.get("hint"):
        parts.append(e["hint"])
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def parse_target(target):
    if isinstance(target, (Element, Mapping)):
        return target
    s = str(target)
    if is_ref(s):
        return {"ref": s}
    m = re.match(r"(id|text):(.*)", s, re.S)
    return {m[1]: m[2]} if m else {"any": s}


def show_target(target):
    if isinstance(target, str):
        return target
    return json.dumps(describe_element(target) if isinstance(target, Element) else target, ensure_ascii=False)


class Snapshot:
    def __init__(self, elements):
        self.all = elements
        self.elements = [e for e in elements if _interesting(e)]
        for number, element in enumerate(self.elements, 1):
            element.ref = f"e{number}"
        self.dump = None  # the helper's id for this look, which its taps are checked against
        self.seq = None  # the helper's last UI event before it was read

    @classmethod
    def from_xml(cls, xml, hints=()):
        return cls(parse_dump(xml, hints))

    def matches(self, target):
        """Elements matching a target. A plain string means: that resource id, else that exact text, content
        description or placeholder, else the same ignoring case."""
        t = parse_target(target)
        # An element, perhaps from an earlier dump: its ref may number something else here.
        if is_element(t):
            wanted = signature(t)
            return [e for e in self.elements if signature(e) == wanted]
        if t.get("ref"):
            return [e for e in self.elements if e.ref == t["ref"]]
        if "any" in t:
            wanted = t["any"]
            for test in (
                lambda e: wanted in (e.id, e.resource_id),
                lambda e: wanted in (e.text, e.desc) or bool(e.hint) and wanted == e.hint,
                lambda e: any(v and v.lower() == wanted.lower() for v in (e.text, e.desc, e.hint)),
            ):
                hits = [e for e in self.elements if test(e)]
                if hits:
                    return hits
            return []
        wanted_id, text = t.get("id"), t.get("text")
        if wanted_id is None and text is None:
            raise CtlError(f"Bad target: {show_target(target)}")
        return [
            e
            for e in self.elements
            if (wanted_id is None or wanted_id in (e.id, e.resource_id))
            and (text is None or text in (e.text, e.desc) or bool(e.hint) and text == e.hint)
        ]

    def find(self, target):
        hits = self.matches(target)
        return hits[0] if hits else None

    def has(self, target):
        return bool(self.matches(target))

    def one(self, target):
        """Exactly one match, or an error saying why not."""
        hits = self.matches(target)
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise CtlError(f"Not on screen: {show_target(target)}")
        listed = [
            f"{e.ref} {e.id or e.class_name} {json.dumps(e.text or e.desc, ensure_ascii=False)} at {e.center[0]},{e.center[1]}"
            for e in hits
        ]
        raise CtlError(f"{len(hits)} elements match {show_target(target)}; use a ref from snapshot: {'; '.join(listed)}")

    def contains_text(self, text):
        """Whether any text, description or placeholder contains the string, ignoring case."""
        wanted = text.lower()
        return any(wanted in value.lower() for e in self.elements for value in (e.text, e.desc, e.hint))

    def texts(self):
        return [e.text or e.desc for e in self.elements if e.text or e.desc]

    def at(self, point):
        """Every element under a point, whatever it is."""
        x, y = point
        return [e for e in self.all if e.bounds[0] <= x < e.bounds[2] and e.bounds[1] <= y < e.bounds[3]]

    def disabled(self, element):
        """A disabled element, or a disabled clickable ancestor that would receive the tap."""
        if not element.enabled:
            return True
        e = element
        while e:
            if e.clickable:
                return not e.enabled
            e = e.parent
        return False
