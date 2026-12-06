from datetime import date

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from genview.models import Event, EventType, Individual, Place, Tree, TreeMembership


class PlaceListSortTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.tree = Tree.objects.create(name="Place Sort Tree")
        self.viewer = User.objects.create_user("place_viewer", password="password")
        TreeMembership.objects.create(
            user=self.viewer, gedcom_tree=self.tree, role=TreeMembership.Role.VIEWER
        )
        birth, _ = EventType.objects.get_or_create(
            tag="BIRT",
            defaults={"name": "Birth", "category": EventType.Category.INDIVIDUAL},
        )
        person = Individual.objects.create(
            gedcom_tree=self.tree, given_name="John", surname="Wyman"
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=person,
            event_type=birth,
            parsed_date=date(1851, 1, 1),
        )
        self.zebra = Place.objects.create(gedcom_tree=self.tree, name="Zebra")
        self.crediton = Place.objects.create(gedcom_tree=self.tree, name="Crediton")
        self.boston = Place.objects.create(gedcom_tree=self.tree, name="Boston")
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=person,
            event_type=birth,
            place=self.crediton,
            parsed_date=date(1851, 3, 12),
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=person,
            event_type=birth,
            place=self.crediton,
            parsed_date=date(1852, 4, 1),
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=person,
            event_type=birth,
            place=self.boston,
            parsed_date=date(1860, 5, 1),
        )
        self.url = reverse("genview:place-list", kwargs={"tree_id": self.tree.pk})
        self.client.login(username="place_viewer", password="password")

    def _names(self, response):
        return [place.name for place in response.context["places"]]

    def test_default_sort_is_name_ascending(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._names(response), ["Boston", "Crediton", "Zebra"])
        self.assertContains(response, "sort=name")
        self.assertContains(response, "sort=event_count")

    def test_sort_by_name_descending(self):
        response = self.client.get(self.url, {"sort": "name", "dir": "desc"})
        self.assertEqual(self._names(response), ["Zebra", "Crediton", "Boston"])

    def test_sort_by_event_count_descending(self):
        response = self.client.get(self.url, {"sort": "event_count", "dir": "desc"})
        self.assertEqual(self._names(response), ["Crediton", "Boston", "Zebra"])

    def test_sort_by_event_count_ascending(self):
        response = self.client.get(self.url, {"sort": "event_count", "dir": "asc"})
        self.assertEqual(self._names(response), ["Zebra", "Boston", "Crediton"])

    def test_unknown_sort_falls_back_to_name(self):
        response = self.client.get(self.url, {"sort": "latitude", "dir": "desc"})
        self.assertEqual(self._names(response), ["Zebra", "Crediton", "Boston"])
        self.assertEqual(response.context["current_sort"], "name")
