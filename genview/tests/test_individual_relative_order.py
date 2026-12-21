from datetime import date

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from genview.models import ChildFamilyLink, Event, EventType, Family, Individual, Tree, TreeMembership


def _etype(tag, name, category=EventType.Category.INDIVIDUAL):
    et, _ = EventType.objects.get_or_create(
        tag=tag, defaults={"name": name, "category": category}
    )
    return et


class IndividualRelativeOrderTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.tree = Tree.objects.create(name="Relative Order Tree")
        self.viewer = User.objects.create_user("order_viewer", password="password")
        TreeMembership.objects.create(
            user=self.viewer, gedcom_tree=self.tree, role=TreeMembership.Role.VIEWER
        )
        birth = _etype("BIRT", "Birth")
        death = _etype("DEAT", "Death")
        marr = _etype("MARR", "Marriage", EventType.Category.FAMILY)

        self.father = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Father", surname="Wyman"
        )
        self.mother = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Mother", surname="Wyman"
        )
        self.person = Individual.objects.create(
            gedcom_tree=self.tree, given_name="John", surname="Wyman"
        )
        self.younger = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Younger", surname="Wyman"
        )
        self.older = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Older", surname="Wyman"
        )
        self.undated = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Undated", surname="Wyman"
        )
        for person, when in (
            (self.father, date(1800, 1, 1)),
            (self.mother, date(1805, 1, 1)),
            (self.person, date(1830, 6, 1)),
            (self.younger, date(1835, 1, 1)),
            (self.older, date(1828, 5, 1)),
        ):
            Event.objects.create(
                gedcom_tree=self.tree,
                individual=person,
                event_type=birth,
                parsed_date=when,
            )
            Event.objects.create(
                gedcom_tree=self.tree,
                individual=person,
                event_type=death,
                parsed_date=date(when.year + 70, 1, 1),
            )

        natal = Family.objects.create(
            gedcom_tree=self.tree, husband=self.father, wife=self.mother
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            family=natal,
            event_type=marr,
            parsed_date=date(1825, 5, 12),
        )
        for child in (self.person, self.younger, self.older, self.undated):
            ChildFamilyLink.objects.create(family=natal, child=child)

        self.first_wife = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Anna", surname="First"
        )
        self.second_wife = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Bertha", surname="Second"
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=self.first_wife,
            event_type=birth,
            parsed_date=date(1831, 1, 1),
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=self.first_wife,
            event_type=death,
            parsed_date=date(1860, 1, 1),
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=self.second_wife,
            event_type=birth,
            parsed_date=date(1840, 1, 1),
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=self.second_wife,
            event_type=death,
            parsed_date=date(1910, 1, 1),
        )

        later_family = Family.objects.create(
            gedcom_tree=self.tree, husband=self.person, wife=self.second_wife
        )
        earlier_family = Family.objects.create(
            gedcom_tree=self.tree, husband=self.person, wife=self.first_wife
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            family=later_family,
            event_type=marr,
            parsed_date=date(1862, 4, 1),
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            family=earlier_family,
            event_type=marr,
            parsed_date=date(1851, 3, 12),
        )
        later_child = Individual.objects.create(
            gedcom_tree=self.tree, given_name="LateChild", surname="Wyman"
        )
        earlier_child = Individual.objects.create(
            gedcom_tree=self.tree, given_name="EarlyChild", surname="Wyman"
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=later_child,
            event_type=birth,
            parsed_date=date(1864, 1, 1),
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=earlier_child,
            event_type=birth,
            parsed_date=date(1852, 8, 1),
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=later_child,
            event_type=death,
            parsed_date=date(1920, 1, 1),
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=earlier_child,
            event_type=death,
            parsed_date=date(1920, 1, 1),
        )
        ChildFamilyLink.objects.create(family=later_family, child=later_child)
        ChildFamilyLink.objects.create(family=earlier_family, child=earlier_child)

        self.url = reverse(
            "genview:individual-detail",
            kwargs={"tree_id": self.tree.pk, "pk": self.person.pk},
        )
        self.client.login(username="order_viewer", password="password")

    def test_siblings_are_oldest_first(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        names = [sib.given_name for sib in response.context["visible_siblings"]]
        self.assertEqual(names, ["Older", "Younger", "Undated"])

    def test_spousal_families_are_oldest_marriage_first(self):
        response = self.client.get(self.url)
        families = response.context["spousal_families"]
        partners = [
            fam.wife.given_name if fam.wife_id else None for fam in families
        ]
        self.assertEqual(partners, ["Anna", "Bertha"])
        html = response.content.decode()
        families_html = html.split("Familien &amp; Kinder", 1)[-1]
        if families_html == html:
            families_html = html.split("Familien & Kinder", 1)[-1]
        self.assertLess(families_html.index("Anna"), families_html.index("Bertha"))
        self.assertLess(families_html.index("EarlyChild"), families_html.index("LateChild"))
        siblings_html = html.split("Geschwister", 1)[-1].split("Familien", 1)[0]
        self.assertLess(siblings_html.index("Older"), siblings_html.index("Younger"))

    def test_parent_card_shows_marriage_year(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        parent_card_html = response.content.decode().split("👪 Eltern", 1)[-1].split(
            "👦👧 Geschwister", 1
        )[0]
        self.assertIn("⚭ 1825", parent_card_html)
