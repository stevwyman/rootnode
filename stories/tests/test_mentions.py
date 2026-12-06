from datetime import date

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from genview.models import Event, EventType, Individual, MediaObject, Tree
from stories.mentions import extract_mention_ids, render_story_body
from stories.models import StoryPage


class MentionParseTests(TestCase):
    def test_extracts_unique_ids_by_kind(self):
        body = (
            "[Anna](person:12) and [Anna again](person:12) "
            "married into [Wyman](family:3) at [Crediton](place:9)."
        )
        ids = extract_mention_ids(body)
        self.assertEqual(ids["person"], [12])
        self.assertEqual(ids["family"], [3])
        self.assertEqual(ids["place"], [9])

    def test_render_escapes_html_and_keeps_markdown(self):
        tree = Tree.objects.create(name="Mentions")
        html = render_story_body(
            "**Hi** <script>alert(1)</script>",
            tree_id=tree.pk,
            apply_privacy=False,
        ).html
        self.assertIn("<strong>Hi</strong>", html)
        self.assertNotIn("<script>", html)
        self.assertIn("alert(1)", html)

    def test_fenced_code_block_uses_pre_and_code(self):
        tree = Tree.objects.create(name="Mentions")
        html = render_story_body(
            "Intro\n\n```\nSELECT * FROM person\nWHERE id = 1\n```\n",
            tree_id=tree.pk,
            apply_privacy=False,
        ).html
        self.assertIn("<pre>", html)
        self.assertIn("<code>", html)
        self.assertIn("SELECT * FROM person", html)
        self.assertIn("WHERE id = 1", html)
        self.assertNotIn("<script>", html)

    def test_markdown_table_is_rendered(self):
        tree = Tree.objects.create(name="Tables")
        html = render_story_body(
            "| Ort | Jahr |\n| --- | --- |\n| Crediton | 1851 |\n",
            tree_id=tree.pk,
            apply_privacy=False,
        ).html
        self.assertIn("<table", html)
        self.assertIn("Crediton", html)
        self.assertIn("1851", html)
        self.assertIn("table-sm", html)

    def test_headings_get_anchors_and_toc_entries(self):
        tree = Tree.objects.create(name="Headings")
        rendered = render_story_body(
            "## Auswanderung\n\nText\n\n### Die Überfahrt\n\nMehr",
            tree_id=tree.pk,
            apply_privacy=False,
        )
        self.assertEqual(
            [(row["level"], row["text"]) for row in rendered.headings],
            [(2, "Auswanderung"), (3, "Die Überfahrt")],
        )
        self.assertIn('id="auswanderung"', rendered.html)
        self.assertTrue(any(row["id"] == "auswanderung" for row in rendered.headings))


class MentionPrivacyTests(TestCase):
    def setUp(self):
        self.tree = Tree.objects.create(name="Privacy Tree")
        self.living = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Living", surname="Person"
        )
        self.historical = Individual.objects.create(
            gedcom_tree=self.tree, given_name="Old", surname="Soul"
        )
        birth, _ = EventType.objects.get_or_create(
            tag="BIRT",
            defaults={"name": "Birth", "category": EventType.Category.INDIVIDUAL},
        )
        Event.objects.create(
            gedcom_tree=self.tree,
            individual=self.historical,
            event_type=birth,
            parsed_date=date(1800, 1, 1),
        )

    def test_living_person_is_redacted_when_privacy_applies(self):
        body = f"[Living](person:{self.living.pk}) and [Old](person:{self.historical.pk})"
        rendered = render_story_body(body, tree_id=self.tree.pk, apply_privacy=True)
        self.assertIn("vertraulich", rendered.html)
        self.assertNotIn(self.living.get_absolute_url(), rendered.html)
        self.assertIn(self.historical.get_absolute_url(), rendered.html)
        self.assertEqual(rendered.individuals, [self.historical])

    def test_missing_person_is_plain_text(self):
        rendered = render_story_body(
            "[Ghost](person:99999)",
            tree_id=self.tree.pk,
            apply_privacy=False,
        )
        self.assertNotIn("href=", rendered.html)
        self.assertIn("Ghost", rendered.html)


class StoryPageAndMediaLinkTests(TestCase):
    def setUp(self):
        self.tree = Tree.objects.create(name="CMS Links")
        self.published = StoryPage.objects.create(
            gedcom_tree=self.tree,
            title="Zielseite",
            status=StoryPage.Status.PUBLISHED,
            body="Ziel",
        )
        self.draft = StoryPage.objects.create(
            gedcom_tree=self.tree,
            title="Nur intern",
            status=StoryPage.Status.DRAFT,
            body="Entwurf",
        )

    def test_page_link_resolves_for_published_story(self):
        html = render_story_body(
            f"Siehe [Kapitel](page:{self.published.pk}).",
            tree_id=self.tree.pk,
            apply_privacy=False,
        ).html
        self.assertIn(self.published.get_absolute_url(), html)
        self.assertIn("story-mention-page", html)

    def test_draft_page_link_is_plain_for_readers(self):
        html = render_story_body(
            f"[Geheim](page:{self.draft.pk})",
            tree_id=self.tree.pk,
            apply_privacy=True,
            can_edit=False,
        ).html
        self.assertNotIn(self.draft.get_absolute_url(), html)
        self.assertIn("Geheim", html)

    def test_editor_can_follow_draft_page_link(self):
        html = render_story_body(
            f"[Geheim](page:{self.draft.pk})",
            tree_id=self.tree.pk,
            apply_privacy=False,
            can_edit=True,
        ).html
        self.assertIn(self.draft.get_absolute_url(), html)


@override_settings(MEDIA_ROOT="/tmp/rootnode_test_media")
class StoryMediaEmbedTests(TestCase):
    def setUp(self):
        self.tree = Tree.objects.create(name="Media Embeds")
        self.photo = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Haus",
            category=MediaObject.Category.PHOTO,
            file=SimpleUploadedFile("house.jpg", b"jpeg", content_type="image/jpeg"),
        )
        self.pdf = MediaObject.objects.create(
            gedcom_tree=self.tree,
            title="Urkunde",
            category=MediaObject.Category.DOCUMENT,
            file=SimpleUploadedFile("deed.pdf", b"pdf", content_type="application/pdf"),
        )

    def test_image_markdown_becomes_img(self):
        html = render_story_body(
            f"![Haus in Crediton](media:{self.photo.pk})",
            tree_id=self.tree.pk,
            apply_privacy=False,
        ).html
        self.assertIn("<img", html)
        self.assertIn("story-media", html)
        self.assertIn(
            reverse(
                "genview:media-file",
                kwargs={"tree_id": self.tree.pk, "pk": self.photo.pk},
            ),
            html,
        )

    def test_document_markdown_becomes_link(self):
        html = render_story_body(
            f"![Urkunde](media:{self.pdf.pk})",
            tree_id=self.tree.pk,
            apply_privacy=False,
        ).html
        self.assertNotIn("<img", html)
        self.assertIn(self.pdf.get_absolute_url(), html)
        self.assertIn("Urkunde", html)

    def test_media_mention_link_points_at_detail(self):
        html = render_story_body(
            f"[Urkunde](media:{self.pdf.pk})",
            tree_id=self.tree.pk,
            apply_privacy=False,
        ).html
        self.assertIn(self.pdf.get_absolute_url(), html)
        self.assertIn("story-mention-media", html)

    def test_private_image_is_redacted_for_guests(self):
        self.photo.is_private = True
        self.photo.save(update_fields=["is_private"])
        html = render_story_body(
            f"![Haus](media:{self.photo.pk})",
            tree_id=self.tree.pk,
            apply_privacy=True,
        ).html
        self.assertNotIn("<img", html)
        self.assertIn("vertraulich", html)


class MentionSyncTests(TestCase):
    def test_save_syncs_mentions_for_this_tree_only(self):
        tree = Tree.objects.create(name="A")
        other = Tree.objects.create(name="B")
        person = Individual.objects.create(
            gedcom_tree=tree, given_name="Anna", surname="Schmidt"
        )
        Individual.objects.create(
            gedcom_tree=other, given_name="Other", surname="Tree"
        )
        user = User.objects.create_user("author", password="password")
        page = StoryPage.objects.create(
            gedcom_tree=tree,
            title="Story",
            body=f"[Anna](person:{person.pk}) [Nope](person:99999)",
            status=StoryPage.Status.PUBLISHED,
            created_by=user,
            updated_by=user,
        )
        self.assertEqual(list(page.mentioned_individuals.all()), [person])
        self.assertEqual(
            page.get_absolute_url(),
            reverse("stories:detail", kwargs={"tree_id": tree.pk, "pk": page.pk}),
        )