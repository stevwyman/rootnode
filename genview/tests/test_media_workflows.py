from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from genview.models import Event, EventType, Individual, MediaObject, Source, Tree, TreeMembership


class MediaWorkflowConsistencyTests(TestCase):
    def setUp(self):
        self.tree = Tree.objects.create(name="Media workflow tree")
        self.editor = User.objects.create_user("workflow_editor", password="password")
        TreeMembership.objects.create(
            user=self.editor,
            gedcom_tree=self.tree,
            role=TreeMembership.Role.ADMIN,
        )
        self.person = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Ada", surname="Lovelace"
        )
        self.media = MediaObject.objects.create(
            gedcom_tree=self.tree, title="Shared record"
        )
        self.client.login(username="workflow_editor", password="password")

    def test_replacing_a_file_regenerates_both_thumbnails(self):
        with patch("genview.signals.generate_thumbnail_for_instance") as generate:
            self.media.file = SimpleUploadedFile(
                "replacement.jpg", b"replacement", content_type="image/jpeg"
            )
            self.media.save()

        self.assertEqual(generate.call_count, 2)
        self.assertEqual({call.args[1] for call in generate.call_args_list}, {"mini", "small"})

    def test_person_scoped_remove_unlinks_shared_media_without_deleting_it(self):
        other_person = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Charles", surname="Babbage"
        )
        self.media.individuals.add(self.person, other_person)
        source = Source.objects.create(gedcom_tree=self.tree, title="Archive")
        self.media.sources.add(source)

        response = self.client.post(
            reverse(
                "genview:media-unlink-person",
                kwargs={"tree_id": self.tree.pk, "pk": self.media.pk, "person_pk": self.person.pk},
            )
        )

        self.assertRedirects(
            response,
            reverse("genview:individual-detail", kwargs={"tree_id": self.tree.pk, "pk": self.person.pk}),
        )
        self.assertTrue(MediaObject.objects.filter(pk=self.media.pk).exists())
        self.assertFalse(self.media.individuals.filter(pk=self.person.pk).exists())
        self.assertTrue(self.media.individuals.filter(pk=other_person.pk).exists())
        self.assertTrue(self.media.sources.filter(pk=source.pk).exists())

    def test_existing_media_picker_excludes_media_already_linked_to_event_and_source(self):
        event_type = EventType.objects.create(tag="TEST", name="Test")
        event = Event.objects.create(
            gedcom_tree=self.tree, event_type=event_type, individual=self.person
        )
        source = Source.objects.create(gedcom_tree=self.tree, title="Archive")
        linked = self.media
        available = MediaObject.objects.create(gedcom_tree=self.tree, title="Available")
        event.media_objects.add(linked)
        source.media_objects.add(linked)

        event_response = self.client.get(
            reverse("genview:add-existing-media-to-event", kwargs={"tree_id": self.tree.pk, "event_id": event.pk})
        )
        source_response = self.client.get(
            reverse("genview:add-existing-media-to-source", kwargs={"tree_id": self.tree.pk, "source_id": source.pk})
        )

        self.assertEqual(list(event_response.context["form"].fields["media_objects"].queryset), [available])
        self.assertEqual(list(source_response.context["form"].fields["media_objects"].queryset), [available])


class IndividualCreateRelationshipContextTests(TestCase):
    def setUp(self):
        self.tree = Tree.objects.create(name="Person workflow tree")
        self.editor = User.objects.create_user("person_workflow_editor", password="password")
        TreeMembership.objects.create(
            user=self.editor, gedcom_tree=self.tree, role=TreeMembership.Role.EDITOR
        )
        self.client.login(username="person_workflow_editor", password="password")

    def test_invalid_relationship_context_does_not_create_a_person(self):
        before = Individual.objects.filter(gedcom_tree=self.tree).count()
        response = self.client.post(
            reverse("genview:individual-add", kwargs={"tree_id": self.tree.pk}) + "?partner_of=999999",
            {"given_name": "Must not persist", "sex": Individual.Sex.UNKNOWN},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Individual.objects.filter(gedcom_tree=self.tree).count(), before)
        self.assertContains(response, "gehört nicht zu diesem Stammbaum")

    def test_conflicting_relationship_contexts_do_not_create_a_person(self):
        parent = Individual.objects.create(gedcom_tree=self.tree, given_name="Parent")
        before = Individual.objects.filter(gedcom_tree=self.tree).count()
        response = self.client.post(
            reverse("genview:individual-add", kwargs={"tree_id": self.tree.pk})
            + f"?partner_of={parent.pk}&single_parent={parent.pk}",
            {"given_name": "Must not persist", "sex": Individual.Sex.UNKNOWN},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Individual.objects.filter(gedcom_tree=self.tree).count(), before)
        self.assertContains(response, "nur einen Beziehungskontext")
