"""PDF exports for pedigree reports, rendered with PyMuPDF.

The exports deliberately create static PDFs in memory.  They are only served
to an authenticated user who may access the selected tree.
"""

from __future__ import annotations

import pymupdf

from .walking import BIRT, DEAT, collect_ancestors, event_date_text, event_for, families_of, marriage_event


INK = (0.12, 0.16, 0.22)
MUTED = (0.38, 0.43, 0.50)
ACCENT = (0.12, 0.40, 0.66)
PAPER = (0.98, 0.985, 0.99)
CARD = (1.0, 1.0, 1.0)
LINE = (0.78, 0.82, 0.87)
BAPTISM_TAGS = ("BAPM", "CHR")


def _event_line(label, event) -> str:
    if not event:
        return ""
    date_text = event_date_text(event)
    place = event.place.name if event.place_id else ""
    if date_text and place:
        return f"{label} {date_text} - {place}"
    if date_text:
        return f"{label} {date_text}"
    if place:
        return f"{label} {place}"
    return ""


def _marriage_lines(person, apply_privacy: bool) -> list[str]:
    lines: list[str] = []
    for family in families_of(person):
        if apply_privacy and family.is_confidential:
            continue
        event = marriage_event(family)
        if not event:
            continue
        line = _event_line("Heirat", event)
        if line and line not in lines:
            lines.append(line)
    return lines[:2]


def _baptism_event(person):
    for event in person.events.all():
        if getattr(event.event_type, "tag", None) in BAPTISM_TAGS:
            return event
    return None


def _portrait_bytes(person, apply_privacy: bool) -> bytes | None:
    cached = getattr(person, "_prefetched_objects_cache", {}).get("media_objects", [])
    for media in cached:
        if not media.is_image:
            continue
        if apply_privacy and (media.is_private or getattr(media, "is_confidential", False)):
            continue
        try:
            with media.file.open("rb") as stream:
                return stream.read()
        except (OSError, ValueError):
            continue
    return None


def _draw_wrapped(page, rect, text, *, size, font="helv", color=INK, align=0):
    if not text:
        return
    page.insert_textbox(rect, text, fontsize=size, fontname=font, color=color, align=align)


def _draw_person_card(
    page, rect, person, *, apply_privacy: bool, number: int | None = None, include_marriage: bool = True
):
    shape = page.new_shape()
    shape.draw_rect(rect)
    shape.finish(color=LINE, fill=CARD, width=0.8)
    shape.commit()

    inset = 11
    text_left = rect.x0 + inset
    portrait = _portrait_bytes(person, apply_privacy)
    if portrait:
        image_rect = pymupdf.Rect(rect.x0 + inset, rect.y0 + 29, rect.x0 + 62, rect.y0 + 80)
        try:
            page.insert_image(image_rect, stream=portrait, keep_proportion=True)
            text_left = image_rect.x1 + 9
        except (RuntimeError, ValueError):
            pass

    if number is not None:
        _draw_wrapped(
            page,
            pymupdf.Rect(rect.x1 - 33, rect.y0 + 8, rect.x1 - 9, rect.y0 + 25),
            str(number),
            size=8,
            font="hebo",
            color=ACCENT,
            align=2,
        )
    _draw_wrapped(
        page,
        pymupdf.Rect(text_left, rect.y0 + 10, rect.x1 - 40, rect.y0 + 35),
        person.full_name(),
        size=10,
        font="hebo",
    )
    birth = event_for(person, BIRT)
    death = event_for(person, DEAT)
    lines = [_event_line("Geb.", birth)]
    if include_marriage:
        lines.extend(_marriage_lines(person, apply_privacy))
    lines.append(_event_line("Gest.", death))
    y = rect.y0 + 40
    for line in (line for line in lines if line):
        _draw_wrapped(page, pymupdf.Rect(text_left, y, rect.x1 - inset, y + 15), line, size=6.9, color=MUTED)
        y += 14


def _draw_book_person_section(page, rect, person, *, role: str, child_node, number: int, apply_privacy: bool):
    """Draw one half of a family sheet, styled after historic family forms."""
    shape = page.new_shape()
    shape.draw_rect(rect)
    shape.finish(color=LINE, fill=CARD, width=0.8)
    shape.commit()
    _draw_wrapped(page, pymupdf.Rect(rect.x0 + 14, rect.y0 + 12, rect.x1 - 50, rect.y0 + 28), role.upper(), size=7.5, font="hebo", color=ACCENT)
    _draw_wrapped(page, pymupdf.Rect(rect.x1 - 42, rect.y0 + 10, rect.x1 - 14, rect.y0 + 27), str(number), size=9, font="hebo", color=ACCENT, align=2)

    text_left = rect.x0 + 16
    portrait = _portrait_bytes(person, apply_privacy)
    if portrait:
        image_rect = pymupdf.Rect(rect.x0 + 16, rect.y0 + 42, rect.x0 + 104, rect.y0 + 130)
        try:
            page.insert_image(image_rect, stream=portrait, keep_proportion=True)
            text_left = image_rect.x1 + 16
        except (RuntimeError, ValueError):
            pass

    _draw_wrapped(page, pymupdf.Rect(text_left, rect.y0 + 42, rect.x1 - 16, rect.y0 + 68), person.full_name(), size=14, font="hebo")
    child_label = f"{role.title()} von {child_node.ahnentafel}: {child_node.person.full_name()}"
    _draw_wrapped(page, pymupdf.Rect(text_left, rect.y0 + 70, rect.x1 - 16, rect.y0 + 86), child_label, size=7.4, color=MUTED)

    lines = [
        _event_line("Geboren", event_for(person, BIRT)),
        _event_line("Getauft", _baptism_event(person)),
        _event_line("Gestorben", event_for(person, DEAT)),
    ]
    y = rect.y0 + 148
    for line in (line for line in lines if line):
        _draw_wrapped(page, pymupdf.Rect(rect.x0 + 16, y, rect.x1 - 16, y + 18), line, size=8.5, color=INK)
        page.draw_line(pymupdf.Point(rect.x0 + 16, y + 18), pymupdf.Point(rect.x1 - 16, y + 18), color=LINE, width=0.45)
        y += 25


def _new_document(title: str):
    document = pymupdf.open()
    document.set_metadata({"title": title, "author": "RootNode", "subject": "Genealogy report"})
    return document


def _finish(document) -> bytes:
    try:
        return document.tobytes(garbage=4, deflate=True)
    finally:
        document.close()


def ancestor_chart_pdf(tree, root, generations: int, *, apply_privacy: bool) -> bytes:
    """One bottom-up, organisation-chart-style pedigree page."""
    nodes = collect_ancestors(tree.pk, root.pk, generations, apply_privacy=apply_privacy)
    by_number = {node.ahnentafel: node.person for node in nodes if node.ahnentafel}
    deepest = max((node.generation for node in nodes), default=0)
    card_width, card_height = 184, 106
    margin, header = 34, 65
    column_width, row_height = card_width + 24, card_height + 34
    page_width = max(842, margin * 2 + (2**deepest) * column_width)
    page_height = max(595, header + margin * 2 + (deepest + 1) * row_height)
    document = _new_document("Vorfahrenbaum")
    page = document.new_page(width=page_width, height=page_height)
    page.draw_rect(page.rect, color=PAPER, fill=PAPER)
    _draw_wrapped(
        page,
        pymupdf.Rect(margin, 18, page_width - margin, 56),
        f"Vorfahrenbaum - {root.full_name()} ({deepest + 1} Generationen)",
        size=17,
        font="hebo",
    )
    _draw_wrapped(
        page,
        pymupdf.Rect(margin, 46, page_width - margin, 60),
        "Die jüngste Generation steht unten; die Vorfahren steigen nach oben an.",
        size=7.5,
        color=MUTED,
    )

    positions = {}
    for number, person in by_number.items():
        generation = number.bit_length() - 1
        slot = number - (2**generation)
        span = 2 ** (deepest - generation)
        x_center = margin + (slot + 0.5) * span * column_width
        x0 = x_center - card_width / 2
        y0 = header + margin + (deepest - generation) * row_height
        rect = pymupdf.Rect(x0, y0, x0 + card_width, y0 + card_height)
        positions[number] = rect

    for number, rect in positions.items():
        for parent_number in (number * 2, number * 2 + 1):
            parent_rect = positions.get(parent_number)
            if not parent_rect:
                continue
            child_x = rect.x0 + rect.width / 2
            parent_x = parent_rect.x0 + parent_rect.width / 2
            junction_y = (rect.y0 + parent_rect.y1) / 2
            page.draw_line(pymupdf.Point(child_x, rect.y0), pymupdf.Point(child_x, junction_y), color=LINE, width=0.8)
            page.draw_line(pymupdf.Point(child_x, junction_y), pymupdf.Point(parent_x, junction_y), color=LINE, width=0.8)
            page.draw_line(pymupdf.Point(parent_x, junction_y), pymupdf.Point(parent_x, parent_rect.y1), color=LINE, width=0.8)
    for number, person in by_number.items():
        _draw_person_card(page, positions[number], person, apply_privacy=apply_privacy, number=number)
    return _finish(document)


def _ancestor_families(tree, root, generations: int, *, apply_privacy: bool):
    nodes = collect_ancestors(tree.pk, root.pk, generations, apply_privacy=apply_privacy)
    visible_people = {node.person.pk: node.person for node in nodes}
    families = []
    seen = set()
    for node in nodes:
        if node.generation >= generations:
            continue
        links = list(node.person.parental_families.all())
        if not links:
            continue
        family = links[0].family
        if not family or family.pk in seen:
            continue
        if apply_privacy and family.is_confidential:
            continue
        seen.add(family.pk)
        husband = visible_people.get(family.husband_id)
        wife = visible_people.get(family.wife_id)
        if husband or wife:
            families.append((node, family, husband, wife))
    return families


def ancestor_book_pdf(tree, root, generations: int, *, apply_privacy: bool) -> bytes:
    """One modern family sheet per ancestor family."""
    families = _ancestor_families(tree, root, generations, apply_privacy=apply_privacy)
    document = _new_document("Vorfahren-Familienbuch")
    if not families:
        page = document.new_page(width=595, height=842)
        _draw_wrapped(page, pymupdf.Rect(48, 76, 547, 128), "Vorfahren-Familienbuch", size=22, font="hebo")
        _draw_wrapped(page, pymupdf.Rect(48, 135, 547, 170), f"Für {root.full_name()} wurden keine Vorfahrenfamilien gefunden.", size=11, color=MUTED)
        return _finish(document)

    for index, (child_node, family, husband, wife) in enumerate(families, start=1):
        page = document.new_page(width=595, height=842)
        page.draw_rect(page.rect, color=PAPER, fill=PAPER)
        _draw_wrapped(page, pymupdf.Rect(42, 29, 553, 65), "Vorfahren-Familienbuch", size=18, font="hebo")
        child_name = child_node.person.full_name()
        _draw_wrapped(page, pymupdf.Rect(42, 63, 553, 80), f"Eltern von {child_node.ahnentafel}: {child_name}", size=8.5, color=MUTED)
        _draw_wrapped(page, pymupdf.Rect(510, 38, 553, 55), str(index), size=9, font="hebo", color=ACCENT, align=2)

        if husband:
            _draw_book_person_section(
                page, pymupdf.Rect(42, 105, 553, 316), husband, role="Vater", child_node=child_node,
                apply_privacy=apply_privacy, number=child_node.ahnentafel * 2,
            )
        else:
            _draw_wrapped(page, pymupdf.Rect(42, 172, 553, 205), "Vater unbekannt", size=12, color=MUTED, align=1)

        marriage = marriage_event(family)
        marriage_text = _event_line("Heirat", marriage) or "Heiratsdaten nicht erfasst"
        page.draw_line(pymupdf.Point(42, 352), pymupdf.Point(553, 352), color=LINE, width=1)
        _draw_wrapped(page, pymupdf.Rect(55, 331, 540, 368), marriage_text, size=10, font="hebo", color=ACCENT, align=1)
        page.draw_line(pymupdf.Point(42, 385), pymupdf.Point(553, 385), color=LINE, width=1)

        if wife:
            _draw_book_person_section(
                page, pymupdf.Rect(42, 421, 553, 632), wife, role="Mutter", child_node=child_node,
                apply_privacy=apply_privacy, number=child_node.ahnentafel * 2 + 1,
            )
        else:
            _draw_wrapped(page, pymupdf.Rect(42, 488, 553, 521), "Mutter unbekannt", size=12, color=MUTED, align=1)

        _draw_wrapped(page, pymupdf.Rect(42, 790, 553, 808), f"{root.full_name()} - Seite {index} von {len(families)}", size=7.5, color=MUTED, align=1)
    return _finish(document)
