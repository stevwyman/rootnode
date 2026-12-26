"""HTML and PDF rendering for the ancestor family-book report.

The layout lives in a Django template rather than in PDF drawing commands so
it can be reviewed in a browser and adjusted with ordinary HTML and CSS.
"""

from __future__ import annotations

import base64
import mimetypes

import pymupdf

from django.template.loader import render_to_string

from .walking import BIRT, DEAT, collect_ancestors, event_date_text


BAPTISM_TAGS = ("BAPM", "CHR")
BURIAL_TAGS = ("BURI", "CREM")


def _events_for_tags(events, tags):
    return [event for event in events if getattr(event.event_type, "tag", None) in tags]


def _event_data(label: str, event) -> dict | None:
    date_text = event_date_text(event)
    place = event.place.short_name if event.place_id else ""
    if not date_text and not place:
        return None
    return {"label": label, "date": date_text, "place": place}


def _facts_for(person) -> list[dict]:
    events = list(person.events.all())
    entries = (
        ("Geboren", _events_for_tags(events, (BIRT,))),
        ("Getauft", _events_for_tags(events, BAPTISM_TAGS)),
        ("Gestorben", _events_for_tags(events, (DEAT,))),
        ("Bestattet", _events_for_tags(events, BURIAL_TAGS)),
    )
    return [
        fact
        for label, grouped_events in entries
        for event in grouped_events
        if (fact := _event_data(label, event)) is not None
    ]


def _portrait_data_url(person, apply_privacy: bool) -> str:
    """Return a small embedded portrait without ever opening the original."""
    media_objects = getattr(person, "_prefetched_objects_cache", {}).get("media_objects", [])
    for media in media_objects:
        if not media.is_image:
            continue
        if apply_privacy and (media.is_private or media.is_confidential):
            continue
        for field_name in ("thumb_mini", "thumb_small"):
            thumbnail = getattr(media, field_name, None)
            if not thumbnail or not thumbnail.name:
                continue
            try:
                with thumbnail.open("rb") as stream:
                    payload = stream.read()
            except (OSError, ValueError):
                continue
            mime_type = mimetypes.guess_type(thumbnail.name)[0] or "image/jpeg"
            encoded = base64.b64encode(payload).decode("ascii")
            return f"data:{mime_type};base64,{encoded}"
    return ""


def _initials(person) -> str:
    names = person.full_name().split()
    return "".join(name[0] for name in names[:2]).upper() or "?"


def _person_data(person, *, role: str, number: int, child, apply_privacy: bool) -> dict | None:
    if person is None:
        return None
    return {
        "role": role,
        "number": number,
        "name": person.full_name(),
        "relationship": f"{role} von {child.ahnentafel}: {child.person.full_name()}",
        "portrait": _portrait_data_url(person, apply_privacy),
        "initials": _initials(person),
        "facts": _facts_for(person),
    }


def _families(tree, root, generations: int, *, apply_privacy: bool) -> list[dict]:
    nodes = collect_ancestors(tree.pk, root.pk, generations, apply_privacy=apply_privacy)
    visible_people = {node.person.pk: node.person for node in nodes}
    sheets: list[dict] = []
    seen_families: set[int] = set()
    for child in nodes:
        if child.generation >= generations:
            continue
        parent_link = next(iter(child.person.parental_families.all()), None)
        family = parent_link.family if parent_link else None
        if family is None or family.pk in seen_families:
            continue
        if apply_privacy and family.is_confidential:
            continue
        seen_families.add(family.pk)
        marriage_events = [
            event for event in family.events.all()
            if getattr(event.event_type, "tag", None) == "MARR"
        ]
        marriages = [
            fact for event in marriage_events
            if (fact := _event_data("Heirat", event)) is not None
        ]
        sheets.append(
            {
                "child": {"number": child.ahnentafel, "name": child.person.full_name()},
                "father": _person_data(
                    visible_people.get(family.husband_id),
                    role="Vater",
                    number=child.ahnentafel * 2,
                    child=child,
                    apply_privacy=apply_privacy,
                ),
                "mother": _person_data(
                    visible_people.get(family.wife_id),
                    role="Mutter",
                    number=child.ahnentafel * 2 + 1,
                    child=child,
                    apply_privacy=apply_privacy,
                ),
                "marriages": marriages,
            }
        )
    return sheets


def ancestor_book_context(tree, root, generations: int, *, apply_privacy: bool) -> dict:
    """Return presentation-only data for the shared HTML and PDF template."""
    sheets = _families(tree, root, generations, apply_privacy=apply_privacy)
    for number, sheet in enumerate(sheets, start=1):
        sheet["page_number"] = number
        sheet["page_count"] = len(sheets)
    return {"root_name": root.full_name(), "sheets": sheets}


def render_ancestor_book_html(context: dict, *, preview: bool = False, pdf_url: str = "") -> str:
    return render_to_string(
        "genview/reports/ancestor_book.html",
        {**context, "preview": preview, "pdf_url": pdf_url},
    )


def _render_pdf_from_html(html: str):
    """Render portable HTML with PyMuPDF's built-in story engine."""
    story = pymupdf.Story(html=html)
    mediabox = pymupdf.Rect(0, 0, 595, 842)  # A4
    content_rect = pymupdf.Rect(36, 34, 559, 808)

    def rectfn(_rect_num, _filled):
        return mediabox, content_rect, pymupdf.Matrix(1, 1)

    return story.write_with_links(rectfn)


def ancestor_book_pdf(tree, root, generations: int, *, apply_privacy: bool) -> bytes:
    """Render the template-based family book as an in-memory PDF response."""
    context = ancestor_book_context(
        tree, root, generations, apply_privacy=apply_privacy
    )
    document = pymupdf.open()
    sheets = context["sheets"] or [None]
    try:
        for sheet in sheets:
            html = render_to_string(
                "genview/reports/ancestor_book_pdf_sheet.html",
                {"root_name": context["root_name"], "sheet": sheet},
            )
            rendered = _render_pdf_from_html(html)
            try:
                document.insert_pdf(rendered)
            finally:
                rendered.close()
        return document.tobytes(garbage=4, deflate=True)
    finally:
        document.close()
