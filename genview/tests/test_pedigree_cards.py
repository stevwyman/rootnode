from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from genview.models import (
    ChildFamilyLink,
    Event,
    EventType,
    Family,
    Individual,
    Place,
    Tree,
    TreeMembership,
)


class PedigreeCardTests(TestCase):
    def setUp(self):
        self.tree = Tree.objects.create(name="Pedigree test tree")
        self.user = User.objects.create_user(username="viewer", password="password")
        TreeMembership.objects.create(
            user=self.user, gedcom_tree=self.tree, role=TreeMembership.Role.VIEWER
        )
        self.person = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Emma", surname="Example"
        )
        self.father = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Johann", surname="Example"
        )
        family = Family.objects.create(gedcom_tree=self.tree, husband=self.father)
        ChildFamilyLink.objects.create(family=family, child=self.person)

        birth = EventType.objects.create(tag="BIRT", name="Birth")
        death = EventType.objects.create(tag="DEAT", name="Death")
        place = Place.objects.create(
            gedcom_tree=self.tree, name="Hamburg, Deutschland"
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=self.father,
            event_type=birth,
            parsed_date=date(1900, 5, 1),
            place=place,
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=self.father,
            event_type=death,
            parsed_date=date(1980, 1, 1),
            place=place,
        )
        self.client.login(username="viewer", password="password")

    def test_pedigree_shows_years_and_short_place_names_only(self):
        response = self.client.get(
            reverse(
                "genview:individual-detail",
                kwargs={"tree_id": self.tree.pk, "pk": self.person.pk},
            )
        )
        self.assertEqual(response.status_code, 200)
        pedigree = response.content.decode().split('id="pedigree"', 1)[1].split(
            'id="map-pane"', 1
        )[0]
        self.assertIn("* 1900 · Hamburg", pedigree)
        self.assertIn("† 1980 · Hamburg", pedigree)
        self.assertNotIn("Hamburg, Deutschland", pedigree)
        self.assertNotIn("Datum hier", pedigree)
