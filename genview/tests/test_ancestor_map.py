from datetime import date

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from genview.ancestor_map import build_ancestor_map_locations, person_map_initials
from genview.models import (
    ChildFamilyLink,
    Event,
    EventType,
    Family,
    Individual,
    MediaObject,
    Place,
    Tree,
    TreeMembership,
)


def _etype(tag, name, category=EventType.Category.INDIVIDUAL, visible=True):
    et, created = EventType.objects.get_or_create(
        tag=tag,
        defaults={"name": name, "category": category, "is_visible": visible},
    )
    if not created and (
        et.category != category or et.name != name or et.is_visible != visible
    ):
        et.category = category
        et.name = name
        et.is_visible = visible
        et.save(update_fields=["category", "name", "is_visible"])
    return et


def _event(tree, *, individual=None, family=None, tag="BIRT", name="Birth", when=None, place=None):
    category = (
        EventType.Category.FAMILY if tag == "MARR" else EventType.Category.INDIVIDUAL
    )
    return Event.objects.create(
        gedcom_tree=tree,
        individual=individual,
        family=family,
        event_type=_etype(tag, name, category),
        parsed_date=when,
        place=place,
    )


def _place(tree, name, lat, lng):
    return Place.objects.create(
        gedcom_tree=tree,
        name=name,
        latitude=lat,
        longitude=lng,
    )


class PersonMapInitialsTests(TestCase):
    def setUp(self):
        self.tree = Tree.objects.create(name="Initials Tree")

    def test_given_and_surname_letters(self):
        person = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Johann", surname="Müller"
        )
        self.assertEqual(person_map_initials(person), "JM")

    def test_skips_non_letters_and_falls_back(self):
        person = Individual.objects.create(
            gedcom_tree=self.tree, given_name="123", surname=""
        )
        self.assertEqual(person_map_initials(person), "?")


@override_settings(MEDIA_ROOT="/tmp/rootnode_test_media")
class AncestorMapPayloadTests(TestCase):
    def setUp(self):
        self.tree = Tree.objects.create(name="Ancestor Map Tree")
        self.child = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Lea", surname="Kind"
        )
        self.father = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Otto", surname="Vater"
        )
        self.mother = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Maria", surname="Mutter"
        )
        self.gfather = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Hans", surname="Großvater"
        )
        self.outsider = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Fremde", surname="Frau"
        )
        parents = Family.objects.create(
            gedcom_tree=self.tree, husband=self.father, wife=self.mother
        )
        ChildFamilyLink.objects.create(child=self.child, family=parents)
        grandparents = Family.objects.create(
            gedcom_tree=self.tree, husband=self.gfather, wife=None
        )
        ChildFamilyLink.objects.create(child=self.father, family=grandparents)

        self.herford = _place(self.tree, "Herford", 52.114600, 8.673400)
        self.berlin = _place(self.tree, "Berlin", 52.520000, 13.405000)
        self.koeln = _place(self.tree, "Köln", 50.937500, 6.960300)
        self.no_coords = Place.objects.create(
            gedcom_tree=self.tree, name="Unbekannt"
        )

        _event(
            self.tree,
            individual=self.child,
            tag="BIRT",
            when=date(1920, 1, 1),
            place=self.herford,
        )
        _event(
            self.tree,
            individual=self.child,
            tag="DEAT",
            name="Death",
            when=date(1990, 1, 1),
            place=self.herford,
        )
        _event(
            self.tree,
            individual=self.child,
            tag="OCCU",
            name="Beruf",
            when=date(1940, 1, 1),
            place=self.berlin,
        )
        _event(
            self.tree,
            individual=self.father,
            tag="BIRT",
            when=date(1890, 1, 1),
            place=self.koeln,
        )
        self.marriage = Family.objects.create(
            gedcom_tree=self.tree, husband=self.father, wife=self.outsider
        )
        _event(
            self.tree,
            family=self.marriage,
            tag="MARR",
            name="Heirat",
            when=date(1915, 6, 1),
            place=self.berlin,
        )
        _event(
            self.tree,
            individual=self.gfather,
            tag="BIRT",
            when=date(1860, 1, 1),
            place=self.no_coords,
        )
        hidden = _etype("EVEN", "Hidden", visible=False)
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=self.mother,
            event_type=hidden,
            parsed_date=date(1892, 1, 1),
            place=self.berlin,
        )

        portrait = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Otto",
            category=MediaObject.Category.PHOTO,
            is_portrait=True,
            file=SimpleUploadedFile("otto.jpg", b"jpeg", content_type="image/jpeg"),
        )
        portrait.individuals.add(self.father)

    def test_dedupes_person_place_and_includes_family_events(self):
        locations = build_ancestor_map_locations(self.child, self.tree.pk, False)
        by_place = {loc["place"]: loc for loc in locations}
        self.assertEqual(set(by_place), {"Herford", "Berlin", "Köln"})

        herford_people = by_place["Herford"]["people"]
        self.assertEqual([p["id"] for p in herford_people], [self.child.pk])
        self.assertTrue(herford_people[0]["is_root"])
        self.assertEqual(herford_people[0]["initials"], "LK")

        berlin_ids = {p["id"] for p in by_place["Berlin"]["people"]}
        self.assertEqual(berlin_ids, {self.child.pk, self.father.pk})
        self.assertNotIn(self.outsider.pk, berlin_ids)
        self.assertNotIn(self.mother.pk, berlin_ids)

        otto = next(p for p in by_place["Berlin"]["people"] if p["id"] == self.father.pk)
        self.assertIn("/thumb/mini/", otto["portrait_url"])
        self.assertEqual(otto["initials"], "OV")
        self.assertEqual(otto["generation"], 1)

    def test_guest_privacy_omits_living_ancestor(self):
        living = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Lebend", surname="Ahne"
        )
        _event(
            self.tree,
            individual=living,
            tag="BIRT",
            when=date.today(),
            place=self.berlin,
        )
        family = Family.objects.create(gedcom_tree=self.tree, wife=living)
        ChildFamilyLink.objects.create(child=self.gfather, family=family)

        public = build_ancestor_map_locations(self.child, self.tree.pk, True)
        names = [person["name"] for loc in public for person in loc["people"]]
        self.assertNotIn(living.civil_name(), names)

        private = build_ancestor_map_locations(self.child, self.tree.pk, False)
        private_names = [person["name"] for loc in private for person in loc["people"]]
        self.assertIn(living.civil_name(), private_names)


class AncestorMapViewTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.tree = Tree.objects.create(name="Map View Tree")
        self.user = User.objects.create_user(username="viewer", password="password")
        TreeMembership.objects.create(
            user=self.user, gedcom_tree=self.tree, role="VIEWER"
        )
        self.person = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Clara", surname="Sicht"
        )
        _event(
            self.tree,
            individual=self.person,
            tag="BIRT",
            when=date(1880, 5, 1),
            place=_place(self.tree, "Bielefeld", 52.021300, 8.534800),
        )
        self.url = reverse(
            "genview:individual-detail",
            kwargs={"tree_id": self.tree.pk, "pk": self.person.pk},
        )

    def test_detail_page_includes_ancestor_map_tab_and_payload(self):
        self.client.login(username="viewer", password="password")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="ancestor-map-tab"')
        self.assertContains(response, 'id="ancestor-map-locations"')
        self.assertContains(response, "leaflet.markercluster.js")
        locations = response.context["ancestor_map_locations"]
        self.assertEqual(len(locations), 1)
        self.assertEqual(locations[0]["place"], "Bielefeld")
        self.assertEqual(locations[0]["people"][0]["initials"], "CS")
