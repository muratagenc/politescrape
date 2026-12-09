"""A small DOM and CSS-like selectors built on html.parser (no third-party parser).

Selectors: tag, .class, #id, [attr], [attr=value], combined (a.title[href]), descendant (div.item h2).
A field spec may end in @attr to read an attribute: "a.title@href"; otherwise the element's text is returned.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
MAX_DEPTH = 200        # deeper tags are kept as siblings, so hostile nesting cannot exhaust the recursion limit
PART = re.compile(r"([#.]?)([\w-]+)|\[([\w-]+)(?:=[\"']?([^\"'\]]*)[\"']?)?\]")


class Node:
    def __init__(self, tag: str, attrs: dict, parent: "Node | None" = None):
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.children: list = []

    def walk(self):
        for c in self.children:
            if isinstance(c, Node):
                yield c
                yield from c.walk()

    def text(self) -> str:
        parts = [c if isinstance(c, str) else c.text() for c in self.children
                 if isinstance(c, str) or c.tag not in ("script", "style")]
        return re.sub(r"\s+", " ", " ".join(parts)).strip()

    def select(self, selector: str) -> list["Node"]:
        chain = selector.split()
        if not chain:
            return []
        found = [self]
        for simple in chain:
            nxt, seen = [], set()
            for root in found:
                for n in root.walk():
                    if id(n) not in seen and _matches(n, simple):
                        seen.add(id(n))
                        nxt.append(n)
            found = nxt
        return found


def _matches(node: Node, simple: str) -> bool:
    for m in PART.finditer(simple):
        prefix, name, attr, value = m.groups()
        if attr:
            if attr not in node.attrs or (value is not None and node.attrs[attr] != value):
                return False
        elif prefix == ".":
            if name not in node.attrs.get("class", "").split():
                return False
        elif prefix == "#":
            if node.attrs.get("id") != name:
                return False
        elif node.tag != name.lower():
            return False
    return True


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("[document]", {})
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        if len(self.stack) >= MAX_DEPTH:
            self.stack.pop()                             # the new tag becomes a sibling and keeps its own text
        node = Node(tag, {k: (v or "") for k, v in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(Node(tag, {k: (v or "") for k, v in attrs}, self.stack[-1]))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):      # tolerate unclosed inner tags
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def parse(html: str) -> Node:
    b = _Builder()
    b.feed(html)
    b.close()
    return b.root


def field(node: Node, spec: str) -> str:
    selector, _, attr = spec.partition("@")
    hits = node.select(selector) if selector.strip() else [node]
    if not hits:
        return ""
    return hits[0].attrs.get(attr, "") if attr else hits[0].text()


def records(root: Node, item: str | None, fields: dict[str, str]) -> list[dict]:
    """One dict per `item` element (or one for the whole page), skipping completely empty ones."""
    nodes = root.select(item) if item else [root]
    out = [{name: field(n, spec) for name, spec in fields.items()} for n in nodes]
    return [r for r in out if any(r.values())]
