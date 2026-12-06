from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import bleach
import markdown
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.utils.text import slugify
from django.utils.translation import gettext as _
from markdown.extensions import Extension
from markdown.treeprocessors import Treeprocessor

MENTION_LINK_RE = re.compile(
    r"\[([^\]]*)\]\((person|family|place|page|media):(\d+)\)",
    re.IGNORECASE,
)
HREF_RE = re.compile(r"^(person|family|place|page|media):(\d+)$", re.IGNORECASE)

ALLOWED_TAGS = [
    "p",
    "br",
    "strong",
    "em",
    "b",
    "i",
    "ul",
    "ol",
    "li",
    "h1",
    "h2",
    "h3",
    "h4",
    "blockquote",
    "code",
    "pre",
    "hr",
    "a",
    "span",
    "table",
    "thead",
    "tbody",
    "tr",
    "th",
    "td",
    "img",
    "figure",
    "figcaption",
]
ALLOWED_ATTRIBUTES = {
    "a": ["href", "class", "title"],
    "span": ["class"],
    "code": ["class"],
    "pre": ["class"],
    "h2": ["id"],
    "h3": ["id"],
    "table": ["class"],
    "th": ["align", "colspan", "rowspan"],
    "td": ["align", "colspan", "rowspan"],
    "img": ["src", "alt", "class", "title"],
    "figure": ["class"],
}


def extract_mention_ids(body: str) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {"person": [], "family": [], "place": []}
    seen: dict[str, set[int]] = {"person": set(), "family": set(), "place": set()}
    for _label, kind, pk_text in MENTION_LINK_RE.findall(body or ""):
        kind = kind.lower()
        if kind not in found:
            continue
        pk = int(pk_text)
        if pk in seen[kind]:
            continue
        seen[kind].add(pk)
        found[kind].append(pk)
    return found


def unwrap_anchor(element) -> None:
    element.tag = "span"
    element.attrib.clear()


def _heading_text(element) -> str:
    return "".join(element.itertext()).strip()


class MentionTreeprocessor(Treeprocessor):
    def __init__(self, md, resolver):
        super().__init__(md)
        self.resolver = resolver
        self.resolved: dict[str, list[Any]] = {
            "person": [],
            "family": [],
            "place": [],
        }

    def run(self, root):
        for element in list(root.iter("a")):
            self._resolve_anchor(element)
        for element in list(root.iter("img")):
            self._resolve_image(element)
        for element in root.iter("table"):
            classes = (element.get("class") or "").split()
            if "table" not in classes:
                classes.append("table")
            if "table-sm" not in classes:
                classes.append("table-sm")
            element.set("class", " ".join(classes).strip())
        return root

    def _remember(self, kind: str, obj) -> None:
        if obj is not None and kind in self.resolved:
            self.resolved[kind].append(obj)

    def _resolve_anchor(self, element) -> None:
        href = (element.get("href") or "").strip()
        match = HREF_RE.match(href)
        if not match:
            return
        kind = match.group(1).lower()
        pk = int(match.group(2))
        result = self.resolver(kind, pk)
        state = result.get("state") if result else "missing"
        if state == "ok":
            url = result.get("detail_url") or result["url"]
            element.set("href", url)
            element.set("class", f"story-mention story-mention-{kind}")
            self._remember(kind, result.get("obj"))
        elif state == "hidden":
            unwrap_anchor(element)
            element.set("class", "text-muted")
            element.text = result.get("label") or _("vertraulich")
            for child in list(element):
                element.remove(child)
        else:
            unwrap_anchor(element)

    def _resolve_image(self, element) -> None:
        src = (element.get("src") or "").strip()
        match = HREF_RE.match(src)
        if not match or match.group(1).lower() != "media":
            element.tag = "span"
            element.attrib.clear()
            return
        result = self.resolver("media", int(match.group(2)))
        state = result.get("state") if result else "missing"
        alt = (element.get("alt") or "").strip()
        if state == "ok" and result.get("is_image"):
            element.set("src", result["url"])
            element.set("class", "story-media")
            if alt:
                element.set("alt", alt)
            title = result.get("title") or alt
            if title:
                element.set("title", title)
            return
        if state == "ok":
            label = alt or result.get("title") or _("Medium")
            element.tag = "a"
            element.attrib.clear()
            element.set("href", result.get("detail_url") or result["url"])
            element.set("class", "story-mention story-mention-media")
            element.text = label
            return
        if state == "hidden":
            element.tag = "span"
            element.attrib.clear()
            element.set("class", "text-muted")
            element.text = result.get("label") or _("vertraulich")
            return
        element.tag = "span"
        element.attrib.clear()
        if alt:
            element.text = alt


class MentionExtension(Extension):
    def __init__(self, **kwargs):
        self.resolver = kwargs.pop("resolver")
        self.processor = None
        super().__init__(**kwargs)

    def extendMarkdown(self, md):
        self.processor = MentionTreeprocessor(md, self.resolver)
        md.treeprocessors.register(self.processor, "story_mentions", 8)


class HeadingAnchorTreeprocessor(Treeprocessor):
    def __init__(self, md):
        super().__init__(md)
        self.headings: list[dict] = []

    def run(self, root):
        used: set[str] = set()
        for element in root.iter():
            if element.tag not in ("h2", "h3"):
                continue
            text = _heading_text(element)
            if not text:
                continue
            base = slugify(text, allow_unicode=True) or "abschnitt"
            slug = base
            n = 2
            while slug in used:
                slug = f"{base}-{n}"
                n += 1
            used.add(slug)
            element.set("id", slug)
            self.headings.append(
                {
                    "id": slug,
                    "level": 2 if element.tag == "h2" else 3,
                    "text": text,
                }
            )
        return root


class HeadingAnchorExtension(Extension):
    def __init__(self, **kwargs):
        self.processor = None
        super().__init__(**kwargs)

    def extendMarkdown(self, md):
        self.processor = HeadingAnchorTreeprocessor(md)
        md.treeprocessors.register(self.processor, "story_headings", 4)


@dataclass
class RenderedStory:
    html: str
    individuals: list[Any] = field(default_factory=list)
    families: list[Any] = field(default_factory=list)
    places: list[Any] = field(default_factory=list)
    headings: list[dict] = field(default_factory=list)


def resolve_mention(
    kind: str,
    pk: int,
    *,
    tree_id: int,
    apply_privacy: bool,
    can_edit: bool = False,
) -> dict:
    from genview.mixins import apply_privacy_to_media_qs
    from genview.models import Family, Individual, MediaObject, Place

    from .models import StoryPage

    if kind == "person":
        obj = Individual.objects.filter(pk=pk, gedcom_tree_id=tree_id).first()
        if obj is None:
            return {"state": "missing"}
        if apply_privacy and obj.is_confidential:
            return {"state": "hidden", "label": _("vertraulich")}
        return {"state": "ok", "url": obj.get_absolute_url(), "obj": obj}
    if kind == "family":
        obj = Family.objects.filter(pk=pk, gedcom_tree_id=tree_id).select_related(
            "husband", "wife"
        ).first()
        if obj is None:
            return {"state": "missing"}
        if apply_privacy and obj.is_confidential:
            return {"state": "hidden", "label": _("vertraulich")}
        return {"state": "ok", "url": obj.get_absolute_url(), "obj": obj}
    if kind == "place":
        obj = Place.objects.filter(pk=pk, gedcom_tree_id=tree_id).first()
        if obj is None:
            return {"state": "missing"}
        return {"state": "ok", "url": obj.get_absolute_url(), "obj": obj}
    if kind == "page":
        obj = StoryPage.objects.filter(pk=pk, gedcom_tree_id=tree_id).first()
        if obj is None:
            return {"state": "missing"}
        if obj.status != StoryPage.Status.PUBLISHED and not can_edit:
            return {"state": "missing"}
        return {"state": "ok", "url": obj.get_absolute_url(), "obj": obj}
    if kind == "media":
        raw = MediaObject.objects.filter(pk=pk, gedcom_tree_id=tree_id).first()
        if raw is None:
            return {"state": "missing"}
        visible = apply_privacy_to_media_qs(
            MediaObject.objects.filter(pk=pk, gedcom_tree_id=tree_id),
            apply_privacy,
            tree_id,
        ).first()
        if visible is None or (
            apply_privacy and (raw.is_private or raw.is_confidential)
        ):
            return {"state": "hidden", "label": _("vertraulich")}
        detail_url = raw.get_absolute_url()
        file_url = reverse(
            "genview:media-file",
            kwargs={"tree_id": tree_id, "pk": raw.pk},
        )
        return {
            "state": "ok",
            "url": file_url if raw.is_image else detail_url,
            "detail_url": detail_url,
            "is_image": raw.is_image,
            "title": raw.title or "",
            "obj": raw,
        }
    return {"state": "missing"}


def _unique(items: list[Any]) -> list[Any]:
    seen = set()
    unique = []
    for item in items:
        if item.pk in seen:
            continue
        seen.add(item.pk)
        unique.append(item)
    return unique


def render_story_body(
    body: str,
    *,
    tree_id: int,
    apply_privacy: bool,
    can_edit: bool = False,
) -> RenderedStory:
    text = body or ""
    mention_ext = MentionExtension(
        resolver=lambda kind, pk: resolve_mention(
            kind,
            pk,
            tree_id=tree_id,
            apply_privacy=apply_privacy,
            can_edit=can_edit,
        )
    )
    heading_ext = HeadingAnchorExtension()
    html = markdown.markdown(
        text,
        extensions=["fenced_code", "nl2br", "sane_lists", "tables", mention_ext, heading_ext],
        output_format="html",
    )
    cleaned = bleach.clean(
        html,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        strip=True,
    )
    processor = mention_ext.processor
    individuals = _unique(processor.resolved["person"]) if processor else []
    families = _unique(processor.resolved["family"]) if processor else []
    places = _unique(processor.resolved["place"]) if processor else []
    headings = heading_ext.processor.headings if heading_ext.processor else []
    if not cleaned.strip():
        return RenderedStory(
            html="",
            individuals=individuals,
            families=families,
            places=places,
            headings=headings,
        )
    return RenderedStory(
        html=mark_safe(cleaned),
        individuals=individuals,
        families=families,
        places=places,
        headings=headings,
    )
