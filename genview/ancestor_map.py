"""Locations of a person and their ancestors, for the pedigree map."""

from __future__ import annotations

from django.db.models import Prefetch, Q
from django.urls import reverse

from genview.mixins import apply_privacy_to_event_qs, apply_privacy_to_individual_qs
from genview.models import ChildFamilyLink, Event, Individual, MediaObject

ANCESTOR_MAP_MAX_GENERATIONS = 40


def person_map_initials(person: Individual) -> str:
    """First letter of given name plus first letter of surname, e.g. JM."""
    given = next((ch for ch in (person.given_name or "") if ch.isalpha()), "")
    surname = next((ch for ch in (person.surname or "") if ch.isalpha()), "")
    initials = f"{given}{surname}".upper()
    return initials or "?"


def _ancestor_generations(root_id: int) -> dict[int, int]:
    """Unique-person BFS. Generation 0 is the root."""
    generations = {root_id: 0}
    frontier = [root_id]
    for gen in range(ANCESTOR_MAP_MAX_GENERATIONS):
        if not frontier:
            break
        links = ChildFamilyLink.objects.filter(child_id__in=frontier).select_related("family")
        next_frontier: list[int] = []
        for link in links:
            family = link.family
            if family is None:
                continue
            for parent_id in (family.husband_id, family.wife_id):
                if parent_id and parent_id not in generations:
                    generations[parent_id] = gen + 1
                    next_frontier.append(parent_id)
        frontier = next_frontier
    return generations


def _portrait_url(person: Individual, tree_id: int, apply_privacy: bool) -> str:
    media_list = list(person.media_objects.all())
    if not media_list:
        return ""
    media_list.sort(key=lambda media: (not media.is_portrait, media.pk or 0))
    portrait = media_list[0]
    if not portrait.file or not portrait.file.name:
        return ""
    if not portrait.is_image:
        return ""
    if apply_privacy and (portrait.is_private or portrait.is_confidential):
        return ""
    return reverse(
        "genview:media-thumb",
        kwargs={"tree_id": tree_id, "pk": portrait.pk, "size": "mini"},
    )


def _person_payload(person: Individual, tree_id: int, apply_privacy: bool, generation: int, root_id: int) -> dict:
    return {
        "id": person.pk,
        "name": person.civil_name(),
        "url": person.get_absolute_url(),
        "portrait_url": _portrait_url(person, tree_id, apply_privacy),
        "initials": person_map_initials(person),
        "generation": generation,
        "is_root": person.pk == root_id,
    }


def build_ancestor_map_locations(person: Individual, tree_id: int, apply_privacy: bool) -> list[dict]:
    """One map location per place; each person counted at most once per place."""
    generations = _ancestor_generations(person.pk)
    if not generations:
        return []

    visible_id_set = set(
        apply_privacy_to_individual_qs(
            Individual.objects.filter(gedcom_tree_id=tree_id, pk__in=generations.keys()),
            apply_privacy,
        ).values_list("pk", flat=True)
    )
    if not visible_id_set:
        return []

    events = list(
        apply_privacy_to_event_qs(
            Event.objects.filter(gedcom_tree_id=tree_id)
            .filter(event_type__is_visible=True)
            .filter(
                Q(individual_id__in=visible_id_set)
                | Q(family__husband_id__in=visible_id_set)
                | Q(family__wife_id__in=visible_id_set)
            )
            .filter(place__latitude__isnull=False, place__longitude__isnull=False)
            .select_related("place", "family", "event_type"),
            apply_privacy,
            tree_id,
        )
    )

    involved_ids: set[int] = set()
    for event in events:
        if event.individual_id in visible_id_set:
            involved_ids.add(event.individual_id)
        family = event.family
        if family is not None:
            if family.husband_id in visible_id_set:
                involved_ids.add(family.husband_id)
            if family.wife_id in visible_id_set:
                involved_ids.add(family.wife_id)
    if not involved_ids:
        return []

    people = {
        row.pk: row
        for row in Individual.objects.filter(pk__in=involved_ids).prefetch_related(
            Prefetch(
                "media_objects",
                queryset=MediaObject.objects.order_by("-is_portrait", "id").prefetch_related(
                    "individuals", "families", "events"
                ),
            )
        )
    }

    locations: dict[int, dict] = {}
    person_place_seen: set[tuple[int, int]] = set()

    def add_person_at_place(person_obj: Individual | None, place) -> None:
        if person_obj is None or place is None:
            return
        key = (person_obj.pk, place.pk)
        if key in person_place_seen:
            return
        person_place_seen.add(key)
        loc = locations.setdefault(
            place.pk,
            {
                "place_id": place.pk,
                "place": place.name,
                "lat": float(place.latitude),
                "lng": float(place.longitude),
                "people": {},
            },
        )
        if person_obj.pk not in loc["people"]:
            loc["people"][person_obj.pk] = _person_payload(
                person_obj,
                tree_id,
                apply_privacy,
                generations.get(person_obj.pk, 0),
                person.pk,
            )

    for event in events:
        place = event.place
        if event.individual_id in people:
            add_person_at_place(people[event.individual_id], place)
        family = event.family
        if family is not None:
            if family.husband_id in people:
                add_person_at_place(people[family.husband_id], place)
            if family.wife_id in people:
                add_person_at_place(people[family.wife_id], place)

    result = []
    for loc in locations.values():
        people_list = sorted(
            loc["people"].values(),
            key=lambda row: (row["generation"], row["name"].casefold(), row["id"]),
        )
        result.append(
            {
                "place_id": loc["place_id"],
                "place": loc["place"],
                "lat": loc["lat"],
                "lng": loc["lng"],
                "people": people_list,
            }
        )
    result.sort(key=lambda loc: (loc["place"].casefold(), loc["place_id"]))
    return result
