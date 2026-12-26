from datetime import date

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse

from genview.models import Event, EventType, Family, Individual, MediaObject, Place, Source, Tree, TreeMembership


class MediaObjectListRelationsTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.tree = Tree.objects.create(name="Media List Tree")
        self.editor = User.objects.create_user(username="editor", password="password")
        TreeMembership.objects.create(
            user=self.editor, gedcom_tree=self.tree, role="EDITOR"
        )
        self.husband = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Max", surname="Mustermann"
        )
        self.wife = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Erika", surname="Musterfrau"
        )
        self.family = Family.objects.create(
            gedcom_tree=self.tree, husband=self.husband, wife=self.wife
        )
        birth_type, _ = EventType.objects.get_or_create(
            tag="BIRT", defaults={"name": "Geburt"}
        )
        self.birth = Event.objects.create(
            gedcom_tree=self.tree,
            event_type=birth_type,
            individual=self.husband,
            parsed_date=date(1880, 5, 12),
        )
        self.media = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Taufschein Max",
            category=MediaObject.Category.DOCUMENT,
            file=SimpleUploadedFile("taufschein.pdf", b"pdf", content_type="application/pdf"),
        )
        self.media.individuals.add(self.husband)
        self.media.families.add(self.family)
        self.media.events.add(self.birth)
        self.client.login(username="editor", password="password")
        self.url = reverse("genview:media-list", kwargs={"tree_id": self.tree.pk})

    def test_list_shows_related_people_families_and_events(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Taufschein Max")
        self.assertContains(response, "Personen")
        self.assertContains(response, "Max Mustermann")
        self.assertContains(response, "Familien")
        self.assertContains(response, "Mustermann")
        self.assertContains(response, "Musterfrau")
        self.assertContains(response, "Ereignisse")
        self.assertContains(response, "Geburt")
        self.assertContains(response, "12.05.1880")
        self.assertContains(
            response,
            reverse(
                "genview:event-detail",
                kwargs={"tree_id": self.tree.pk, "pk": self.birth.pk},
            ),
        )

    def test_list_shows_overflow_count_for_extra_events(self):
        occu, _ = EventType.objects.get_or_create(
            tag="OCCU", defaults={"name": "Beruf"}
        )
        extra = []
        for year in (1900, 1901, 1902):
            extra.append(
                Event.objects.create(
                    gedcom_tree=self.tree,
                    event_type=occu,
                    individual=self.husband,
                    parsed_date=date(year, 1, 1),
                    description=f"Job {year}",
                )
            )
        self.media.events.add(*extra)
        response = self.client.get(self.url)
        self.assertContains(response, "weitere")

    def test_unlinked_filter_shows_only_media_without_entities(self):
        orphan = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Verwaiste Datei",
            category=MediaObject.Category.PHOTO,
            file=SimpleUploadedFile("orphan.jpg", b"jpeg", content_type="image/jpeg"),
        )
        place_only = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Nur Ort",
            category=MediaObject.Category.PHOTO,
            file=SimpleUploadedFile("place.jpg", b"jpeg", content_type="image/jpeg"),
        )
        place_only.places.add(
            Place.objects.create(gedcom_tree=self.tree, name="Herford")
        )
        source_only = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Nur Quelle",
            category=MediaObject.Category.DOCUMENT,
            file=SimpleUploadedFile("source.pdf", b"pdf", content_type="application/pdf"),
        )
        source_only.sources.add(
            Source.objects.create(gedcom_tree=self.tree, title="Kirchenbuch")
        )

        response = self.client.get(self.url, {"links": "unlinked"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ohne Verknüpfung")
        self.assertContains(response, orphan.title)
        self.assertNotContains(response, "Taufschein Max")
        self.assertNotContains(response, "Nur Ort")
        self.assertNotContains(response, "Nur Quelle")

    def test_gallery_navigation_keeps_the_filtered_sorted_media_set(self):
        first = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Serie Alpha",
            category=MediaObject.Category.DOCUMENT,
        )
        middle = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Serie Bravo",
            category=MediaObject.Category.DOCUMENT,
        )
        last = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Serie Charlie",
            category=MediaObject.Category.DOCUMENT,
        )
        filters = {"q": "Serie", "sort": "title", "dir": "asc"}
        listing = self.client.get(self.url, filters)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(
            listing.context["gallery_navigation_query"],
            "q=Serie&sort=title&dir=asc&gallery=1",
        )
        detail_url = reverse(
            "genview:media-detail", kwargs={"tree_id": self.tree.pk, "pk": middle.pk}
        )

        detail = self.client.get(detail_url, {**filters, "gallery": "1"})
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.context["gallery_position"], 2)
        self.assertEqual(detail.context["gallery_total"], 3)
        self.assertIn(str(first.pk), detail.context["gallery_previous_url"])
        self.assertIn(str(last.pk), detail.context["gallery_next_url"])
        self.assertEqual(
            detail.context["gallery_return_url"],
            f"{self.url}?q=Serie&sort=title&dir=asc",
        )

    def test_gallery_navigation_never_includes_private_media(self):
        visible_media = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Öffentliches Bild",
            category=MediaObject.Category.PHOTO,
        )
        private_media = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Privates Bild",
            category=MediaObject.Category.PHOTO,
            is_private=True,
        )
        self.tree.is_public = True
        self.tree.save(update_fields=["is_public"])
        self.client.logout()
        detail_url = reverse(
            "genview:media-detail", kwargs={"tree_id": self.tree.pk, "pk": visible_media.pk}
        )

        detail = self.client.get(detail_url, {"gallery": "1", "sort": "id", "dir": "asc"})
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.context["gallery_total"], 2)
        self.assertNotIn(str(private_media.pk), detail.context["gallery_previous_url"])
        self.assertNotIn("gallery_next_url", detail.context)

        private_detail = self.client.get(
            reverse(
                "genview:media-detail",
                kwargs={"tree_id": self.tree.pk, "pk": private_media.pk},
            ),
            {"gallery": "1", "sort": "id", "dir": "asc"},
        )
        self.assertEqual(private_detail.status_code, 403)
