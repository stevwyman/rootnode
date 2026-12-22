import json

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from genview.models import Event, EventType, FaceTag, Individual, MediaObject, Source, Tree, TreeMembership


class PublicSourcePrivacyTests(TestCase):
    def setUp(self):
        self.tree = Tree.objects.create(
            name="Public privacy tree", is_public=True, show_living_people=False
        )
        self.living_person = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Private", surname="Person"
        )
        birth = EventType.objects.create(tag="BIRT", name="Birth")
        private_event = Event.objects.create(
            gedcom_tree=self.tree,
            individual=self.living_person,
            event_type=birth,
        )
        self.private_source = Source.objects.create(
            gedcom_tree=self.tree,
            title="Private birth record",
            text="Contains details about a living person.",
        )
        private_event.sources.add(self.private_source)
        self.public_source = Source.objects.create(
            gedcom_tree=self.tree, title="Public archive"
        )

    def test_guest_cannot_list_or_open_source_linked_to_confidential_event(self):
        list_response = self.client.get(
            reverse("genview:source-list", kwargs={"tree_id": self.tree.pk})
        )
        self.assertContains(list_response, "Public archive")
        self.assertNotContains(list_response, "Private birth record")

        detail_response = self.client.get(
            reverse(
                "genview:source-detail",
                kwargs={"tree_id": self.tree.pk, "pk": self.private_source.pk},
            )
        )
        self.assertEqual(detail_response.status_code, 404)

    def test_guest_cannot_open_source_linked_to_private_media(self):
        media = MediaObject.objects.create(
            gedcom_tree=self.tree, title="Private document", is_private=True
        )
        source = Source.objects.create(gedcom_tree=self.tree, title="Private media source")
        source.media_objects.add(media)

        response = self.client.get(
            reverse("genview:source-detail", kwargs={"tree_id": self.tree.pk, "pk": source.pk})
        )
        self.assertEqual(response.status_code, 404)


class FaceDataConsentTests(TestCase):
    def setUp(self):
        self.tree = Tree.objects.create(name="Face data tree")
        self.admin = User.objects.create_user(username="face_admin", password="password")
        TreeMembership.objects.create(
            user=self.admin, gedcom_tree=self.tree, role=TreeMembership.Role.ADMIN
        )
        self.media = MediaObject.objects.create(gedcom_tree=self.tree, title="Photo")
        self.client.login(username="face_admin", password="password")

    def test_batch_face_scan_requires_tree_consent(self):
        response = self.client.post(
            reverse("genview:media-face-scan-process", kwargs={"tree_id": self.tree.pk}),
            data=json.dumps({"media_id": self.media.pk}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn("keine Einwilligung", response.json()["error"])

    def test_admin_can_purge_all_face_vectors_for_a_tree(self):
        FaceTag.objects.create(
            media=self.media,
            x_percent=1,
            y_percent=1,
            width_percent=10,
            height_percent=10,
            confidence=0.9,
            embedding=[0.1, 0.2],
        )
        response = self.client.post(
            reverse("genview:face-data-purge", kwargs={"tree_id": self.tree.pk})
        )
        self.assertRedirects(
            response,
            reverse("genview:face-suggestion-review", kwargs={"tree_id": self.tree.pk}),
        )
        self.assertFalse(FaceTag.objects.filter(media=self.media).exists())
