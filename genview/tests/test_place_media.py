from datetime import date

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from genview.models import Event, EventType, Individual, MediaObject, Place, Source, Tree, TreeMembership
from genview.utils import merge_multiple_places


@override_settings(MEDIA_ROOT="/tmp/rootnode_test_media")
class PlaceMediaAlbumTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.tree = Tree.objects.create(name="Place Media Tree")
        self.editor = User.objects.create_user(username="editor", password="password")
        TreeMembership.objects.create(
            user=self.editor, gedcom_tree=self.tree, role="EDITOR"
        )
        self.person = Individual.objects.create(
            gedcom_tree=self.tree,
            given_name="Johann",
            name_prefix="von",
            surname="Müller",
        )
        self.place = Place.objects.create(
            gedcom_tree=self.tree,
            name="Lübbecker Straße 12, Herford",
        )
        birth_type, _ = EventType.objects.get_or_create(
            tag="BIRT", defaults={"name": "Geburt"}
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            event_type=birth_type,
            individual=self.person,
            place=self.place,
            parsed_date=date(1880, 3, 12),
        )
        self.photo = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Haus Lübbecker Straße",
            category=MediaObject.Category.PHOTO,
            file=SimpleUploadedFile("house.jpg", b"jpeg", content_type="image/jpeg"),
        )
        self.photo.places.add(self.place)
        self.client.login(username="editor", password="password")

    def test_place_detail_lists_linked_photo(self):
        url = reverse(
            "genview:place-detail",
            kwargs={"tree_id": self.tree.pk, "pk": self.place.pk},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Haus Lübbecker Straße")
        self.assertContains(response, "Neues Foto")

    def test_individual_album_includes_place_photo(self):
        url = reverse(
            "genview:individual-detail",
            kwargs={"tree_id": self.tree.pk, "pk": self.person.pk},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Haus Lübbecker Straße")
        photo_pks = [media.pk for media in response.context["gallery_photos"]]
        self.assertIn(self.photo.pk, photo_pks)

    def test_merging_places_keeps_media_on_master(self):
        duplicate = Place.objects.create(
            gedcom_tree=self.tree,
            name="Lübbecker Str. 12, Herford",
        )
        extra = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Hofseite",
            category=MediaObject.Category.PHOTO,
            file=SimpleUploadedFile("yard.jpg", b"jpeg", content_type="image/jpeg"),
        )
        extra.places.add(duplicate)
        merge_multiple_places(self.place, [duplicate])
        self.assertEqual(set(self.place.media_objects.values_list("pk", flat=True)), {
            self.photo.pk,
            extra.pk,
        })
        self.assertFalse(Place.objects.filter(pk=duplicate.pk).exists())


class SourceTranscriptFormTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.tree = Tree.objects.create(name="Source Tree")
        self.editor = User.objects.create_user(username="src_editor", password="password")
        TreeMembership.objects.create(
            user=self.editor, gedcom_tree=self.tree, role="EDITOR"
        )
        self.client.login(username="src_editor", password="password")

    def test_source_form_has_transcript_field(self):
        url = reverse("genview:source-create", kwargs={"tree_id": self.tree.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Abschrift / Transkript")
        self.assertContains(response, "id_text")

    def test_source_detail_shows_transcript(self):
        source = Source.objects.create(
            gedcom_tree=self.tree,
            title="Kirchenbuch Herford",
            text="Am 12. März 1842 wurde getauft Johann von Müller.",
        )
        url = reverse(
            "genview:source-detail",
            kwargs={"tree_id": self.tree.pk, "pk": source.pk},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Abschrift / Transkript")
        self.assertContains(response, "Am 12. März 1842 wurde getauft Johann von Müller.")
