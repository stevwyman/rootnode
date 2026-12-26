from __future__ import annotations

import json
import os
import mimetypes
import re
from pathlib import Path
from urllib.parse import urlencode

from datetime import date
from itertools import chain
from django.contrib import messages
from django.utils.translation import gettext as _
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, Subquery, OuterRef, Prefetch, Value, IntegerField
from django.db.models import Q, F
from django.db.models.functions import Coalesce
from django.forms import modelformset_factory
from django.http import JsonResponse, FileResponse, Http404, HttpResponseBadRequest
from django.core.paginator import Paginator
from django.views import View
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.generic import ListView, DetailView, CreateView, DeleteView, TemplateView
from django.views.generic.edit import UpdateView, FormView
from django.shortcuts import render, redirect, get_object_or_404
from django.template.loader import render_to_string
from django.urls import reverse_lazy, reverse

from logging import getLogger

from .tree_calendar import (
    collect_upcoming_birthdays,
    collect_upcoming_anniversaries,
    merge_upcoming,
)

logger = getLogger(__name__)

from .models import (
    Individual,
    Family,
    Event,
    EventType,
    EntityTag,
    ChildFamilyLink,
    MediaObject,
    FaceTag,
    DocumentExtractionSuggestion,
    Tree,
    TreeMembership,
    Source,
    Place,
)
from .forms import (
    IndividualForm,
    IndividualSearchForm,
    FamilyForm,
    ChildFamilyLinkForm,
    FamilyAssignSpouseForm,
    MediaObjectForm,
    AddExistingMediaForm,
    EventForm,
    EntityTagForm,
    SourceForm,
    SourceQuickCreateForm,
    PlaceForm,
    AppSettingsForm,
    validate_media_upload,
)
from core.features import FEATURE_COLORIZE, FEATURE_FACE_RECOGNITION, FEATURE_OCR, FEATURE_TREE_QUERY, feature_enabled
from stories.services import story_mentions_for_context
from .mixins import (
    SuperuserRequiredMixin,
    UserPassesTestMixin,
    TreeAccessMixin,
    TreeEditAccessMixin,
    TreeAdminAccessMixin,
    FeatureRequiredMixin,
    user_can_edit_tree,
    user_can_admin_tree,
    user_may_see_tree,
    apply_privacy_to_individual_qs,
    apply_privacy_to_family_qs,
    apply_privacy_to_media_qs,
    apply_privacy_to_source_qs,
    apply_privacy_to_event_qs,
    apply_privacy_for_request,
    public_individual_pks,
    _visible_relative,
    SortableListViewMixin,
    FilterableListViewMixin,
)
from .gov import (
    GovError,
    fetch_object,
    normalize_gov_id,
    search_places,
)
from .utils import get_similar_place_clusters, merge_multiple_places, geocode_place, build_flat_family_tree, generate_thumbnail_for_instance
from .ancestor_map import build_ancestor_map_locations


def home(request):
    """
    Simple landing page that just welcomes the user.
    You can extend it later (e.g. add a dashboard, charts, etc.).
    """
    return render(request, "genview/home.html")


# ----------------------------------------------------------------------
# 1️⃣ Trees
# ----------------------------------------------------------------------


class TreeListView(ListView):
    model = Tree
    template_name = "genview/tree_list.html"
    context_object_name = "trees"

    def get_queryset(self):
        user = self.request.user

        # ==========================================
        # 1. FILTERN: Was darf überhaupt gesehen werden?
        # ==========================================
        if user.is_superuser:
            # Szenario A: Der Boss sieht immer alle Bäume
            qs = Tree.objects.all()
            
        elif user.is_authenticated:
            # Szenario B: Normaler, eingeloggter User
            # Sieht Bäume, die öffentlich sind ODER wo er in der Membership-Tabelle steht
            qs = Tree.objects.filter(
                Q(is_public=True) | Q(memberships__user=user)
            ).distinct() # distinct() verhindert doppelte Zeilen, falls sich Datenbank-Joins überschneiden
            
        else:
            # Szenario C: Nicht eingeloggter Gast (Anonym)
            # Sieht ausnahmslos NUR Bäume, die explizit auf öffentlich stehen
            qs = Tree.objects.filter(is_public=True)


        # ==========================================
        # 2. ANNOTIEREN: Die Rolle für die Buttons anhängen
        # ==========================================
        if user.is_authenticated and not user.is_superuser:
            membership_role = TreeMembership.objects.filter(
                user=user,
                gedcom_tree=OuterRef('pk')
            ).values('role')[:1]

            qs = qs.annotate(user_role=Subquery(membership_role))

        # Neueste Bäume zuerst anzeigen
        return qs.select_related("starting_individual").order_by('-id')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        for tree in context["trees"]:
            tree.visible_starting_individual = _visible_relative(
                tree.starting_individual,
                apply_privacy_for_request(user, tree),
            )
        return context


class TreeDeleteView(LoginRequiredMixin, UserPassesTestMixin, DeleteView):
    model = Tree
    template_name = "genview/tree_confirm_delete.html"
    # Passe den Namen deiner Übersichtsseite hier an!
    success_url = reverse_lazy('genview:tree-list') 
    
    # Da deine URLs vermutlich auf <int:tree_id> lauten:
    pk_url_kwarg = 'tree_id'

    def test_func(self):
        """
        Sicherheits-Check: Nur Superuser (Admins) dürfen einen Baum löschen!
        (Alternativ: prüfen, ob der User der Besitzer des Baumes ist).
        """
        return self.request.user.is_superuser

    def form_valid(self, form):
        """Wird aufgerufen, wenn die Löschung bestätigt wird."""
        tree = self.get_object()
        # Eine Erfolgsmeldung für den Admin setzen
        messages.success(self.request, _("Der Stammbaum '%(name)s' und alle dazugehörigen Daten wurden unwiderruflich gelöscht.") % {"name": tree.name})
        return super().form_valid(form)


class TreeOverviewView(TreeAccessMixin, TemplateView):
    """Per-tree dashboard: statistics and upcoming birthdays / anniversaries."""

    template_name = "genview/tree_overview.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        tree_id = self.kwargs["tree_id"]
        tree = Tree.objects.select_related("starting_individual").get(pk=tree_id)
        context["tree"] = tree
        apply_privacy = self.get_apply_privacy()
        
        context["starting_individual"] = context.get("visible_starting_individual")

        public_ids = public_individual_pks(tree_id) if apply_privacy else None
        public_family_ids = None
        ind_qs = apply_privacy_to_individual_qs(
            Individual.objects.filter(gedcom_tree_id=tree_id), apply_privacy
        )
        fam_qs = apply_privacy_to_family_qs(
            Family.objects.filter(gedcom_tree_id=tree_id),
            apply_privacy,
            tree_id,
            public_ids=public_ids,
        )
        if apply_privacy:
            public_family_ids = fam_qs.values("pk")
        event_qs = apply_privacy_to_event_qs(
            Event.objects.filter(gedcom_tree_id=tree_id),
            apply_privacy,
            tree_id,
            public_ids=public_ids,
            public_family_ids=public_family_ids,
        )
        media_qs = apply_privacy_to_media_qs(
            MediaObject.objects.filter(gedcom_tree_id=tree_id),
            apply_privacy,
            tree_id,
            public_ids=public_ids,
        )

        context["stat_individuals"] = ind_qs.count()
        context["stat_families"] = fam_qs.count()
        context["stat_places"] = tree.places.count()
        context["stat_events"] = event_qs.count()
        media_stats = media_qs.aggregate(
            total=Count("pk"),
            photos=Count("pk", filter=Q(category=MediaObject.Category.PHOTO)),
            documents=Count("pk", filter=Q(category=MediaObject.Category.DOCUMENT)),
        )
        context["stat_media"] = media_stats["total"]
        context["stat_media_photos"] = media_stats["photos"]
        context["stat_media_documents"] = media_stats["documents"]
        context["stat_sources"] = tree.sources.count()

        context["show_living_stats"] = not apply_privacy
        if apply_privacy:
            context["stat_deceased"] = 0
            context["stat_living"] = 0
        else:
            death_tag = EventType.objects.filter(tag="DEAT").first()
            if death_tag:
                context["stat_deceased"] = (
                    Event.objects.filter(
                        gedcom_tree_id=tree_id,
                        event_type=death_tag,
                        individual__isnull=False,
                    )
                    .values("individual_id")
                    .distinct()
                    .count()
                )
            else:
                context["stat_deceased"] = 0
            context["stat_living"] = max(
                context["stat_individuals"] - context["stat_deceased"], 0
            )

        birthdays = collect_upcoming_birthdays(
            tree_id, apply_privacy, public_ids=public_ids
        )
        anniversaries = collect_upcoming_anniversaries(
            tree_id,
            apply_privacy,
            public_ids=public_ids,
            public_family_ids=public_family_ids,
        )
        today_items, upcoming_items = merge_upcoming(birthdays, anniversaries)
        context["calendar_today"] = today_items
        context["calendar_upcoming"] = upcoming_items

        if context.get("can_edit"):
            birt_tag = EventType.objects.filter(tag="BIRT").first()
            without_birth = context["stat_individuals"]
            if birt_tag:
                with_birth = Event.objects.filter(
                    gedcom_tree_id=tree_id,
                    event_type=birt_tag,
                    individual__isnull=False,
                ).values("individual_id").distinct().count()
                without_birth = context["stat_individuals"] - with_birth
            context["maintenance_without_birth"] = max(without_birth, 0)

        if context.get("is_tree_admin"):
            if feature_enabled(FEATURE_FACE_RECOGNITION):
                context["maintenance_unlinked_faces"] = FaceTag.objects.filter(
                    media__gedcom_tree_id=tree_id,
                    individual__isnull=True,
                ).count()
                context["maintenance_face_suggestions"] = FaceTag.objects.filter(
                    media__gedcom_tree_id=tree_id,
                    individual__isnull=True,
                    suggested_individual__isnull=False,
                ).count()
            if feature_enabled(FEATURE_OCR):
                context["maintenance_doc_suggestions"] = DocumentExtractionSuggestion.objects.filter(
                    media__gedcom_tree_id=tree_id,
                    status=DocumentExtractionSuggestion.Status.PENDING,
                ).count()

        return context


class TreeJSONView(TreeAccessMixin, View):
    """
    Gibt ein flaches Array von Knoten für f3 (family-chart) zurück.
    Liest optional die 'max_depth' aus den GET-Parametern aus.
    """
    # Standardwert, falls das Frontend keinen Parameter mitschickt
    default_max_depth = 4 

    def get(self, request, tree_id, individual_id, *args, **kwargs):
        # 1. Person sicher aus der Datenbank holen
        ind = get_object_or_404(Individual, pk=individual_id, gedcom_tree_id=tree_id)
        
        # 2. Gewünschte Tiefe aus dem GET-Parameter der URL auslesen 
        # (z.B. ?max_depth=2 oder Fallback auf default_max_depth)
        try:
            depth_param = request.GET.get('max_depth')
            max_depth = int(depth_param) if depth_param else self.default_max_depth
        except ValueError:
            max_depth = self.default_max_depth
        max_depth = max(1, min(max_depth, 10))

        # 3. Den Baum mit der dynamischen Tiefe aufbauen (PII redaction when privacy applies)
        result = build_flat_family_tree(
            tree_id,
            ind,
            max_depth=max_depth,
            apply_privacy=self.get_apply_privacy(),
        )
        
        # 4. Als JSON zurückgeben
        return JsonResponse(result, safe=False, json_dumps_params={"ensure_ascii": False})


class FamilyTreeView(TreeAccessMixin, TemplateView):
    """
    Renderet das HTML-Template für den Familienstammbaum.
    Die `tree_id` und `individual_id` werden als Kontext-Variablen
    an das Template übergeben, weil das JavaScript sie zum Laden der
    JSON-Daten benötigt.
    """
    template_name = "genview/family_tree.html"

    # -----------------------------------------------------------------
    # URL-Parameter in den Kontext übernehmen
    # -----------------------------------------------------------------
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        # `tree_id` und `individual_id` kommen aus den URL-Captures
        context["tree_id"]       = self.kwargs.get("tree_id")
        context["individual_id"] = self.kwargs.get("individual_id")

        # optional: hier weitere Berechtigungs-Checks einbauen
        # if not self.request.user.has_perm(...):
        #     raise PermissionDenied

        return context


def _split_search_terms(query: str) -> list[str]:
    return [part for part in query.split() if part]


def _individual_name_q(term: str) -> Q:
    return (
        Q(given_name__icontains=term)
        | Q(surname__icontains=term)
        | Q(alternative_names__given_name__icontains=term)
        | Q(alternative_names__surname__icontains=term)
        | Q(gedcom_id__icontains=term)
        | Individual.title_search_q(term)
    )


def _individual_and_q(terms: list[str]) -> Q:
    combined = Q()
    for term in terms:
        combined &= _individual_name_q(term)
    return combined


def _term_q(term: str, fields: list[str]) -> Q:
    """Match *term* in any of the given ORM lookup fields."""
    q = Q()
    for field in fields:
        q |= Q(**{f"{field}__icontains": term})
    return q


def _and_terms_q(terms: list[str], fields: list[str]) -> Q:
    """Every token must match somewhere (across fields)."""
    combined = Q()
    for term in terms:
        combined &= _term_q(term, fields)
    return combined


def _or_terms_q(terms: list[str], fields: list[str]) -> Q:
    """Any token may match anywhere."""
    combined = Q()
    for term in terms:
        combined |= _term_q(term, fields)
    return combined


def _search_queryset_by_tokens(
    qs, query: str, search_fields: list[str], limit: int = 30, extra_term_q=None
):
    """
  Ranked token search for Select2: AND matches first, then OR (up to *limit*).
    """
    terms = _split_search_terms(query)
    if not terms or not (search_fields or extra_term_q):
        return []

    def term_q(term: str) -> Q:
        q = _term_q(term, search_fields) if search_fields else Q()
        if extra_term_q:
            q |= extra_term_q(term)
        return q

    if len(terms) == 1:
        return list(qs.filter(term_q(terms[0])).distinct()[:limit])

    and_q = Q()
    for term in terms:
        and_q &= term_q(term)
    and_pks = list(
        qs.filter(and_q).distinct().values_list("pk", flat=True)[:limit]
    )
    remaining = limit - len(and_pks)
    or_pks: list[int] = []
    if remaining > 0:
        or_q = Q()
        for term in terms:
            or_q |= term_q(term)
        or_pks = list(
            qs.filter(or_q)
            .exclude(pk__in=and_pks)
            .distinct()
            .values_list("pk", flat=True)[:remaining]
        )

    ordered_pks = and_pks + or_pks
    by_pk = {obj.pk: obj for obj in qs.filter(pk__in=ordered_pks)}
    return [by_pk[pk] for pk in ordered_pks if pk in by_pk]


def _media_thumb_url_if_allowed(media, tree_id, apply_privacy) -> str | None:
    """Return authenticated mini-thumb URL when media may be shown to this viewer."""
    if not media or not media.file or not media.file.name:
        return None
    if not (media.is_image or media.is_pdf):
        return None
    if apply_privacy and (media.is_confidential or media.is_private):
        return None
    return reverse(
        "genview:media-thumb",
        kwargs={"tree_id": tree_id, "pk": media.pk, "size": "mini"},
    )


def _profile_media_for_individual(individual) -> MediaObject | None:
    """Prefer prefetched media list; fall back to a DB query."""
    ordered = getattr(individual, "_ordered_media", None)
    if ordered is not None:
        return ordered[0] if ordered else None
    return individual.profile_image


def _search_thumb_for_individual(individual, tree_id, apply_privacy) -> str | None:
    if apply_privacy and individual.is_confidential:
        return None
    return _media_thumb_url_if_allowed(
        _profile_media_for_individual(individual), tree_id, apply_privacy
    )


def _prefetch_individual_profile_media(individuals: list[Individual]) -> None:
    if not individuals:
        return
    enriched = Individual.objects.filter(pk__in=[i.pk for i in individuals]).prefetch_related(
        Prefetch(
            "media_objects",
            queryset=MediaObject.objects.order_by("-is_portrait", "id"),
            to_attr="_ordered_media",
        ),
        Individual.titl_events_prefetch(),
    )
    by_pk = {ind.pk: ind for ind in enriched}
    for individual in individuals:
        if individual.pk in by_pk:
            individual._ordered_media = by_pk[individual.pk]._ordered_media


def _finalize_individual_search_results(
    results: list[Individual], tree_id, apply_privacy
) -> list[Individual]:
    _prefetch_individual_profile_media(results)
    for ind in results:
        ind.search_thumb_url = _search_thumb_for_individual(ind, tree_id, apply_privacy)
    return results


def _format_search_vital_date(parsed, raw) -> str:
    raw = (raw or "").strip()
    if parsed:
        parsed_s = parsed.strftime("%d.%m.%Y")
        if raw and raw != parsed_s:
            return f"{parsed_s} ({raw})"
        return parsed_s
    return raw


def _annotate_individual_search_result(individual, apply_privacy, match: str | None = None):
    individual.search_type = _("Person")
    individual.search_icon = "👤"
    individual.search_match = match
    individual.search_show_thumb = True
    if apply_privacy and individual.is_confidential:
        individual.search_title = _("Vertrauliche Person")
        individual.search_desc = _("Datenschutzgeschützt")
        individual.search_url = None
    else:
        individual.search_title = individual.full_name()
        parts = []
        birth = _format_search_vital_date(
            individual.birth_date, individual.birth_date_raw
        )
        death = _format_search_vital_date(
            individual.death_date, individual.death_date_raw
        )
        if birth:
            parts.append(_("Geboren: %(date)s") % {"date": birth})
        if death:
            parts.append(_("Gestorben: %(date)s") % {"date": death})
        individual.search_desc = " · ".join(parts) if parts else _("Keine Daten")
        individual.search_url = individual.get_absolute_url()


def _iter_phonetic_candidates(base_qs, exclude_pks):
    """Prefetch name fields for in-Python phonetic matching."""
    qs = base_qs.exclude(pk__in=exclude_pks).prefetch_related(
        "alternative_names",
        Individual.titl_events_prefetch(),
    )
    return qs.only(
        "id",
        "given_name",
        "surname",
        "gedcom_id",
        "gedcom_tree_id",
    )


def _search_individuals(
    tree_id,
    query: str,
    apply_privacy,
    *,
    limit_and=20,
    limit_or=20,
    limit_phonetic_and=20,
    limit_phonetic_or=20,
):
    """
    Ranked person search:
      1. exact AND  2. phonetic AND  3. exact OR  4. phonetic OR
    Single-term queries use exact then phonetic only.
    """
    from .phonetics import (
        individual_matches_all_phonetic,
        individual_matches_any_phonetic,
        individual_matches_phonetic_term,
    )

    terms = _split_search_terms(query)
    if not terms:
        return []

    base = apply_privacy_to_individual_qs(
        Individual.objects.filter(gedcom_tree_id=tree_id), apply_privacy
    )
    results = []
    seen: set[int] = set()

    def _add(ind, match: str | None):
        if ind.pk in seen:
            return False
        seen.add(ind.pk)
        _annotate_individual_search_result(ind, apply_privacy, match=match)
        results.append(ind)
        return True

    # ---------- single term: exact → phonetic ----------
    if len(terms) == 1:
        term = terms[0]
        for ind in base.filter(_individual_name_q(term)).distinct()[:limit_and]:
            _add(ind, None)

        phonetic_added = 0
        for ind in _iter_phonetic_candidates(base, seen):
            if phonetic_added >= limit_phonetic_and:
                break
            if individual_matches_phonetic_term(ind, term) and _add(ind, "phonetic"):
                phonetic_added += 1
        return _finalize_individual_search_results(results, tree_id, apply_privacy)

    # ---------- 1) exact AND ----------
    for ind in base.filter(_individual_and_q(terms)).distinct()[:limit_and]:
        _add(ind, "and")

    # ---------- 2) phonetic AND ----------
    phonetic_and_added = 0
    for ind in _iter_phonetic_candidates(base, seen):
        if phonetic_and_added >= limit_phonetic_and:
            break
        if individual_matches_all_phonetic(ind, terms) and _add(ind, "and_phonetic"):
            phonetic_and_added += 1

    # ---------- 3) exact OR ----------
    or_q = Q()
    for term in terms:
        or_q |= _individual_name_q(term)

    or_added = 0
    for ind in base.filter(or_q).exclude(pk__in=seen).distinct()[:limit_or]:
        if _add(ind, "or"):
            or_added += 1
            if or_added >= limit_or:
                break

    # ---------- 4) phonetic OR ----------
    phonetic_or_added = 0
    for ind in _iter_phonetic_candidates(base, seen):
        if phonetic_or_added >= limit_phonetic_or:
            break
        if individual_matches_any_phonetic(ind, terms) and _add(ind, "or_phonetic"):
            phonetic_or_added += 1

    return _finalize_individual_search_results(results, tree_id, apply_privacy)


class GlobalSearchView(TreeAccessMixin, TemplateView):
    template_name = "genview/global_search.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        q = self.request.GET.get('q', '').strip()
        tree_id = self.kwargs.get("tree_id")
        
        results = []

        if q:
            apply_privacy = self.get_apply_privacy()
            terms = _split_search_terms(q)

            individuals = _search_individuals(tree_id, q, apply_privacy)

            # 2. FAMILIEN durchsuchen — omit confidential hits (no name oracle)
            families = apply_privacy_to_family_qs(
                Family.objects.filter(gedcom_tree_id=tree_id).filter(
                    Q(husband__surname__icontains=q) |
                    Q(wife__surname__icontains=q) |
                    Q(gedcom_id__icontains=q)
                ).select_related('husband', 'wife'),
                apply_privacy,
                tree_id,
            )
            visible_families = []
            for fam in families[:10]:
                if apply_privacy and fam.is_confidential:
                    continue
                fam.search_type = _("Familie")
                fam.search_icon = "👪"
                fam.search_title = str(fam)
                fam.search_desc = _("Heirat: %(date)s") % {"date": fam.marriage_date_raw or "?"}
                fam.search_url = fam.get_absolute_url()
                visible_families.append(fam)
            families = visible_families

            # 3. ORTE durchsuchen
            places = Place.objects.filter(gedcom_tree_id=tree_id, name__icontains=q)[:10]
            for place in places:
                place.search_type = _("Ort")
                place.search_icon = "📍"
                place.search_title = place.name
                place.search_desc = _("Ort im Stammbaum")
                place.search_url = place.get_absolute_url()

            # 4. QUELLEN durchsuchen
            sources = apply_privacy_to_source_qs(
                Source.objects.filter(gedcom_tree_id=tree_id, title__icontains=q),
                apply_privacy,
                tree_id,
            )[:10]
            for src in sources:
                src.search_type = _("Quelle")
                src.search_icon = "📚"
                src.search_title = src.title
                src.search_desc = src.author or _("Kein Autor angegeben")
                src.search_url = src.get_absolute_url()

            # 5. Alles zu einer einzigen flachen Liste zusammenketten!
            results = list(chain(individuals, families, places, sources))

        context['results'] = results
        context['q'] = q
        context['search_multi_word'] = len(_split_search_terms(q)) > 1
        return context


def _tree_query_payload_from_request(request) -> dict:
    """Accept JSON body or form fields for the Phase-1 query executor."""
    if request.content_type and "application/json" in request.content_type:
        try:
            data = json.loads(request.body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError(_("Ungültiges JSON."))
        return data if isinstance(data, dict) else {}

    steps = [
        request.POST.get("step_1", ""),
        request.POST.get("step_2", ""),
        request.POST.get("step_3", ""),
        request.POST.get("step_4", ""),
    ]
    path = [s.strip() for s in steps if s and s.strip()]
    extra = request.POST.get("kinship_path", "").strip()
    if extra and not path:
        path = extra
    return {
        "intent": request.POST.get("intent", ""),
        "anchor": request.POST.get("anchor") or "starting_individual",
        "person_id": request.POST.get("person_id") or None,
        "target_id": request.POST.get("target_id") or None,
        "person_name": request.POST.get("person_name") or "",
        "target_name": request.POST.get("target_name") or "",
        "question": request.POST.get("question") or "",
        "kinship_path": path,
    }


def _run_tree_query(tree_id, payload: dict, apply_privacy: bool) -> dict:
    """Parse a natural-language question when present, then execute the plan."""
    from .tree_query import execute_tree_query
    from .tree_query_parse import parse_natural_language_question

    question = str(payload.get("question") or "").strip()
    if question:
        parsed = parse_natural_language_question(question)
        if not parsed["ok"]:
            return {
                "ok": False,
                "error": parsed["error"],
                "intent": "",
                "answer": parsed["error"],
                "facts": {},
                "question": question,
                "parse_source": parsed.get("source"),
                "plan": None,
            }
        result = execute_tree_query(tree_id, parsed["plan"], apply_privacy)
        result["question"] = question
        result["parse_source"] = parsed["source"]
        result["plan"] = parsed["plan"]
        return result
    return execute_tree_query(tree_id, payload, apply_privacy)


class TreeQueryView(FeatureRequiredMixin, TreeAccessMixin, TemplateView):
    """Structured kinship query UI plus natural-language parse (Phase 2)."""

    template_name = "genview/tree_query.html"
    required_feature = FEATURE_TREE_QUERY

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["step_choices"] = [
            ("", "—"),
            ("father", _("Vater")),
            ("mother", _("Mutter")),
            ("spouse", _("Ehepartner/in")),
            ("child", _("Kind")),
            ("sibling", _("Geschwister")),
        ]
        ctx["intent_choices"] = [
            ("resolve_kinship", _("Wer ist das?")),
            ("count_children", _("Anzahl Kinder")),
            ("list_children", _("Kinder auflisten")),
            ("person_facts", _("Daten (Geburt/Tod)")),
            ("person_age", _("Alter")),
            ("relation_between", _("Beziehung zwischen zwei Personen")),
        ]
        ctx["result"] = None
        ctx["result_json"] = ""
        ctx["question"] = ""
        from .llm_client import llm_parser_enabled

        ctx["llm_enabled"] = llm_parser_enabled()
        ctx["form"] = {
            "intent": "resolve_kinship",
            "step_1": "",
            "step_2": "",
            "step_3": "",
            "step_4": "",
            "person_id": "",
            "target_id": "",
        }
        return ctx

    def post(self, request, *args, **kwargs):
        ctx = self.get_context_data()
        try:
            payload = _tree_query_payload_from_request(request)
        except ValueError as exc:
            ctx["result"] = {
                "ok": False,
                "error": str(exc),
                "answer": str(exc),
                "facts": {},
            }
            ctx["result_json"] = json.dumps(ctx["result"], ensure_ascii=False, indent=2)
            return self.render_to_response(ctx)

        ctx["form"] = {
            "intent": payload.get("intent") or "resolve_kinship",
            "step_1": request.POST.get("step_1", ""),
            "step_2": request.POST.get("step_2", ""),
            "step_3": request.POST.get("step_3", ""),
            "step_4": request.POST.get("step_4", ""),
            "person_id": request.POST.get("person_id", ""),
            "target_id": request.POST.get("target_id", ""),
        }
        ctx["question"] = payload.get("question") or ""
        ctx["result"] = _run_tree_query(
            self.kwargs["tree_id"],
            payload,
            apply_privacy=self.get_apply_privacy(),
        )
        ctx["result_json"] = json.dumps(ctx["result"], ensure_ascii=False, indent=2)
        return self.render_to_response(ctx)


class TreeQueryExecuteView(FeatureRequiredMixin, TreeAccessMixin, View):
    """JSON execute endpoint for the structured tree query (LLM/MCP later)."""

    http_method_names = ["post"]
    required_feature = FEATURE_TREE_QUERY

    def post(self, request, *args, **kwargs):
        try:
            payload = _tree_query_payload_from_request(request)
        except ValueError as exc:
            return JsonResponse(
                {"ok": False, "error": str(exc), "answer": str(exc), "facts": {}},
                status=400,
            )

        result = _run_tree_query(
            self.kwargs["tree_id"],
            payload,
            apply_privacy=self.get_apply_privacy(),
        )
        return JsonResponse(result, json_dumps_params={"ensure_ascii": False})

# ----------------------------------------------------------------------
# 2️⃣ Individuals
# ----------------------------------------------------------------------


class IndividualListView(TreeAccessMixin, SortableListViewMixin, FilterableListViewMixin, ListView):
    model = Individual
    template_name = "genview/individual_list.html"
    context_object_name = "people"
    paginate_by = 25  # Helpful if you have thousands of records

    # --- Die Konfiguration für das Sortier-Mixin ---
    sortable_fields = ['given_name', 'surname', 'annotated_birth_date', 'annotated_death_date', 'sex']
    default_sort_field = 'surname'
    default_sort_dir = 'asc'

    # --- NEU: Filter-Konfiguration ---
    search_fields = [
        'given_name', 'surname', 
        'alternative_names__given_name', 'alternative_names__surname' 
    ]
    exact_filter_fields = ['sex']              # Diese Felder müssen exakt übereinstimmen

    def get_extra_search_q(self, search_query: str):
        return Individual.title_search_q(search_query)

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        
        # NEU: 1. Die Subquery für das Geburtsdatum bauen
        # Wir suchen das Geburts-Event, dessen 'individual'-Feld auf die aktuelle Person (OuterRef) zeigt.
        birth_date_sq = Event.objects.filter(
            individual_id=OuterRef('pk'),
            event_type__tag='BIRT'
        ).values('parsed_date')[:1]  # Wichtig: [:1] stellt sicher, dass wir exakt EINEN Wert zurückbekommen

        birth_qs = Event.objects.filter(event_type__tag='BIRT')

        # Wir suchen das Todes-Ereignis für dieselbe Person (OuterRef)
        death_date_sq = Event.objects.filter(
            individual_id=OuterRef('pk'),
            event_type__tag='DEAT'
        ).values('parsed_date')[:1]

        death_qs = Event.objects.filter(event_type__tag='DEAT').select_related('event_type')

        # 2. Basis-QuerySet mit der virtuellen Spalte annotieren
        qs = Individual.objects.filter(
            gedcom_tree_id=tree_id
        ).annotate(
            # Virtuelle Spalte 1: Geburtsdatum für die Sortierung
            annotated_birth_date=Subquery(birth_date_sq),
            # 🔥 NEU: Virtuelle Spalte 2: Sterbedatum für die Sortierung
            annotated_death_date=Subquery(death_date_sq)
        ).prefetch_related(
            # Lädt die Geburts-Events blitzschnell vorab ins Template
            Prefetch("events", queryset=birth_qs, to_attr="birth_events"),
            # 🔥 NEU: Lädt die Todes-Events blitzschnell vorab ins Template
            Prefetch("events", queryset=death_qs, to_attr="death_events"),
            Individual.titl_events_prefetch(),
            "entity_tags",
        )

        # 3. Filter anwenden (aus FilterableListViewMixin)
        filters = self.get_queryset_filters()
        if filters:
            qs = qs.filter(filters)

        # 4. Sortierung anwenden (aus SortableListViewMixin)
        ordering = self.get_ordering()
        if ordering:
            # Prüfen, ob absteigend (Minus-Zeichen) oder aufsteigend sortiert werden soll
            if ordering.startswith('-'):
                # Feldname ohne Minus extrahieren
                field_name = ordering[1:]
                # Absteigend sortieren, leere Werte ans Ende!
                qs = qs.order_by(F(field_name).desc(nulls_last=True))
            else:
                # Aufsteigend sortieren, leere Werte ans Ende!
                qs = qs.order_by(F(ordering).asc(nulls_last=True))

        qs = apply_privacy_to_individual_qs(qs, self.get_apply_privacy())
        return qs.distinct()


def _dtree_format_person(person, tree_id, apply_privacy):
    """Compact dTree node. Confidential relatives are omitted, not redacted in place."""
    if not person:
        return None
    if apply_privacy and person.is_confidential:
        return None

    avatar_url = ""
    if person.profile_image and person.profile_image.file:
        avatar_url = reverse(
            "genview:media-thumb",
            kwargs={"tree_id": tree_id, "pk": person.profile_image.id, "size": "mini"},
        )
    return {
        "name": person.full_name(),
        "class": "node",
        "extra": {
            "id": person.pk,
            "url": person.get_absolute_url(),
            "avatar": avatar_url,
            "b_year": person.birth_year,
            "d_year": person.death_year,
        },
    }


def _dtree_marriage_str(fam, apply_privacy):
    if not fam:
        return ""
    if apply_privacy and fam.is_confidential:
        return ""
    m_year = ""
    if getattr(fam, "marriage_date_parsed", None):
        m_year = fam.marriage_date_parsed.year
    elif getattr(fam, "marriage_date_raw", None):
        import re

        match = re.search(r"\d{4}", fam.marriage_date_raw)
        m_year = match.group() if match else ""
    return f"⚭ {m_year}" if m_year else ""


def _dtree_marriage_branch(family, person, tree_id, apply_privacy):
    partner = family.wife if family.husband_id == person.pk else family.husband
    spouse_node = _dtree_format_person(partner, tree_id, apply_privacy)
    children = []
    for link in family.children.all():
        node = _dtree_format_person(link.child, tree_id, apply_privacy)
        if node:
            children.append(node)
    if spouse_node is None and not children:
        return None
    if spouse_node is None:
        spouse_node = {"name": "", "class": "node", "extra": {}}
    m_str = _dtree_marriage_str(family, apply_privacy)
    if m_str and "extra" in spouse_node:
        spouse_node["extra"]["marriage_info"] = m_str
    return {"spouse": spouse_node, "children": children}


def _visible_media_qs(qs, apply_privacy, tree_id):
    return apply_privacy_to_media_qs(qs, apply_privacy, tree_id)


def _event_date_subquery(*, individual_outer=None, family_outer=None, tag: str):
    qs = Event.objects.filter(event_type__tag=tag)
    if individual_outer is not None:
        qs = qs.filter(individual_id=OuterRef(individual_outer))
    if family_outer is not None:
        qs = qs.filter(family_id=OuterRef(family_outer))
    return Subquery(
        qs.order_by(F("parsed_date").asc(nulls_last=True)).values("parsed_date")[:1]
    )


def people_ordered_by_birth(qs):
    return qs.annotate(
        sort_birth=_event_date_subquery(individual_outer="pk", tag="BIRT")
    ).order_by(F("sort_birth").asc(nulls_last=True), "pk")


def families_ordered_by_marriage(qs):
    return qs.annotate(
        sort_marriage=_event_date_subquery(family_outer="pk", tag="MARR")
    ).order_by(F("sort_marriage").asc(nulls_last=True), "pk")


def _child_links_by_birth():
    return (
        ChildFamilyLink.objects.select_related("child")
        .annotate(
            sort_birth=_event_date_subquery(individual_outer="child_id", tag="BIRT")
        )
        .order_by(F("sort_birth").asc(nulls_last=True), "pk")
        .prefetch_related("child__media_objects", "child__events__event_type")
    )


class IndividualDetailView(TreeAccessMixin, DetailView):
    model = Individual
    template_name = "genview/individual_detail.html"
    context_object_name = "person"

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        
        # 🔥 OPTIMIERT: Alle Prefetches für die Profilbilder (Avatare) der Verwandten hinzugefügt!
        return Individual.objects.filter(gedcom_tree_id=tree_id).prefetch_related(
            "entity_tags",
            "events__event_type",
            "events__entity_tags",
            "events__media_objects",
            
            # Ehepartner + deren Profilbilder
            "families_as_husband__wife__media_objects",
            "families_as_wife__husband__media_objects",
            
            # Kinder-Links + Kinder-Personen + deren Profilbilder
            "families_as_husband__children__child__media_objects",
            "families_as_wife__children__child__media_objects",
            
            # Eltern-Familien + Vater/Mutter + deren Profilbilder (wichtig für Ahnentafel!)
            "parental_families__family__husband__media_objects",
            "parental_families__family__wife__media_objects",
        )

    def get_object(self, queryset=None):
        person = super().get_object(queryset)
        apply_privacy = self.get_apply_privacy()

        if apply_privacy and person.is_confidential:
            raise PermissionDenied(
                "Diese Person unterliegt den Datenschutzrichtlinien. "
                "Sie haben keine Berechtigung, diese Detailseite aufzurufen."
            )
        return person

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        person: Individual = self.object
        
        # Privacy-Flag für das Template zugänglich machen
        apply_privacy = ctx.get('apply_privacy', False)
        tree_id = person.gedcom_tree_id

        # -------------------------------------------------------------
        # 1️⃣ Ehepartner & Familie
        # -------------------------------------------------------------
        spouse = None
        family = None
        husband_fam = person.families_as_husband.first()
        if husband_fam and husband_fam.wife:
            spouse = husband_fam.wife
            family = husband_fam
        if not spouse:
            wife_fam = person.families_as_wife.first()
            if wife_fam and wife_fam.husband:
                spouse = wife_fam.husband
                family = wife_fam

        if apply_privacy and spouse and spouse.is_confidential:
            spouse = None
            family = None
        ctx["spouse"] = spouse
        ctx["family"] = family

        # -------------------------------------------------------------
        # 2️⃣ Kinder
        # -------------------------------------------------------------
        children_links = []
        if husband_fam:
            children_links.extend(list(husband_fam.children.all()))
        if person.families_as_wife.first():
            children_links.extend(list(person.families_as_wife.first().children.all()))

        children_links = list({cl.id: cl for cl in children_links}.values())
        if apply_privacy:
            children_links = [
                cl for cl in children_links
                if cl.child and not cl.child.is_confidential
            ]
        ctx["children_links"] = children_links

        siblings = list(
            people_ordered_by_birth(person.siblings).prefetch_related(
                "media_objects", "events__event_type"
            )
        )
        if apply_privacy:
            siblings = [s for s in siblings if not s.is_confidential]
        ctx["visible_siblings"] = siblings

        spousal_families = list(
            families_ordered_by_marriage(
                Family.objects.filter(Q(husband=person) | Q(wife=person))
            )
            .select_related("husband", "wife")
            .prefetch_related(
                Prefetch("children", queryset=_child_links_by_birth()),
                "husband__media_objects",
                "wife__media_objects",
                "husband__events__event_type",
                "wife__events__event_type",
            )
        )
        ctx["spousal_families"] = spousal_families

        # -------------------------------------------------------------
        # 3️⃣ Eltern-Familien
        # -------------------------------------------------------------
        ctx["parent_families"] = list(person.parental_families.all())

        # -------------------------------------------------------------
        # 4️⃣ Ahnentafel (Pedigree)
        # -------------------------------------------------------------
        father = _visible_relative(person.father, apply_privacy)
        mother = _visible_relative(person.mother, apply_privacy)
        pedigree_people = {
            "person": person,
            "father": father,
            "mother": mother,
            "ff": _visible_relative(father.father if father else None, apply_privacy),
            "fm": _visible_relative(father.mother if father else None, apply_privacy),
            "mf": _visible_relative(mother.father if mother else None, apply_privacy),
            "mm": _visible_relative(mother.mother if mother else None, apply_privacy),
        }
        pedigree_person_ids = [
            relative.pk for relative in pedigree_people.values() if relative is not None
        ]
        vital_events = apply_privacy_to_event_qs(
            Event.objects.filter(
                gedcom_tree_id=tree_id,
                individual_id__in=pedigree_person_ids,
                event_type__tag__in=("BIRT", "DEAT"),
            ).select_related("event_type", "place").order_by("pk"),
            apply_privacy,
            tree_id,
        )
        vitals_by_person = {}
        for event in vital_events:
            vitals_by_person.setdefault(event.individual_id, {}).setdefault(
                event.event_type.tag, event
            )

        def vital_summary(individual, event_tag):
            event = vitals_by_person.get(individual.pk, {}).get(event_tag)
            if not event:
                return "", ""
            if event.parsed_date:
                year = str(event.parsed_date.year)
            else:
                match = re.search(r"\d{4}", event.raw_date or "")
                year = match.group() if match else ""
            place = event.place.short_name if event.place else ""
            return year, place

        def pedigree_card(individual, role):
            if not individual:
                return {"role": role, "person": None}
            birth_year, birth_place = vital_summary(individual, "BIRT")
            death_year, death_place = vital_summary(individual, "DEAT")
            return {
                "role": role,
                "person": individual,
                "birth_year": birth_year,
                "birth_place": birth_place,
                "death_year": death_year,
                "death_place": death_place,
            }

        ctx["pedigree_cards"] = {
            "person": pedigree_card(person, _("Ausgangsperson")),
            "father": pedigree_card(father, _("Vater")),
            "mother": pedigree_card(mother, _("Mutter")),
            "ff": pedigree_card(pedigree_people["ff"], _("Großvater väterlich")),
            "fm": pedigree_card(pedigree_people["fm"], _("Großmutter väterlich")),
            "mf": pedigree_card(pedigree_people["mf"], _("Großvater mütterlich")),
            "mm": pedigree_card(pedigree_people["mm"], _("Großmutter mütterlich")),
        }

        # -------------------------------------------------------------
        # 5️⃣ Events / Timeline
        # -------------------------------------------------------------
        combined_events = Event.objects.filter(event_type__is_visible=True).filter(
            Q(individual=person) | Q(family__husband=person) | Q(family__wife=person)
        ).select_related(
            "event_type",
            "place",
            "family",
            "family__husband",
            "family__wife",
        ).prefetch_related("sources", "media_objects", "entity_tags").order_by(
            F("parsed_date").asc(nulls_last=True)
        )
        combined_events = apply_privacy_to_event_qs(
            combined_events, apply_privacy, tree_id
        )
        ctx["timeline_events"] = combined_events

        # -------------------------------------------------------------
        # 6️⃣ MEDIEN, GALERIE & ALBUM
        # -------------------------------------------------------------
        
        portrait = person.profile_image
        if apply_privacy and portrait and (portrait.is_confidential or portrait.is_private):
            portrait = None
        ctx["portrait"] = portrait

        if apply_privacy and person.is_confidential:
            ctx['photos'] = []
            ctx['documents'] = []
            ctx['gallery_photos'] = []
            ctx['gallery_documents'] = []
        else:
            direct_media = _visible_media_qs(
                person.media_objects.all(), apply_privacy, tree_id
            )
            ctx['photos'] = direct_media.filter(category=MediaObject.Category.PHOTO)
            ctx['documents'] = direct_media.filter(category=MediaObject.Category.DOCUMENT)

            birth_family_ids = ChildFamilyLink.objects.filter(
                child=person
            ).values_list('family_id', flat=True)

            linked_place_ids = Event.objects.filter(gedcom_tree_id=tree_id).filter(
                Q(individual=person)
                | Q(family__husband=person)
                | Q(family__wife=person)
            ).exclude(place_id__isnull=True).values_list("place_id", flat=True)

            all_gallery_media = MediaObject.objects.filter(
                gedcom_tree_id=tree_id
            ).filter(
                Q(individuals=person) | 
                Q(events__individual=person) |
                Q(events__family__husband=person) |
                Q(events__family__wife=person) |
                Q(families__husband=person) |
                Q(families__wife=person) |
                Q(families__in=birth_family_ids) |
                Q(sources__events__individual=person) |
                Q(places__in=linked_place_ids)
            ).distinct().prefetch_related('individuals', 'families', 'events', 'places')
            all_gallery_media = _visible_media_qs(
                all_gallery_media, apply_privacy, tree_id
            )

            g_photos = all_gallery_media.filter(category=MediaObject.Category.PHOTO)
            if portrait:
                g_photos = g_photos.exclude(pk=portrait.pk)
                
            ctx['gallery_photos'] = g_photos
            ctx['gallery_documents'] = all_gallery_media.filter(category=MediaObject.Category.DOCUMENT)

        # -------------------------------------------------------------
        # 7️⃣ Stammbaum JSON für dTree (Kompakte Foto-Version)
        # -------------------------------------------------------------
        tree_data = []
        parent_link = person.parental_families.first()
        spouse_families = ctx["spousal_families"]
        target_node = _dtree_format_person(person, tree_id, apply_privacy)
        if target_node is None:
            ctx["tree_data"] = []
            ctx["lifecycle_stations"] = []
            ctx["ancestor_map_locations"] = []
            return ctx

        target_node["marriages"] = []
        for sp_fam in spouse_families:
            branch = _dtree_marriage_branch(sp_fam, person, tree_id, apply_privacy)
            if branch:
                target_node["marriages"].append(branch)

        if parent_link and (parent_link.family.husband or parent_link.family.wife):
            fam = parent_link.family
            root_person = fam.husband if fam.husband else fam.wife
            spouse_person = fam.wife if fam.husband else None
            root_node = _dtree_format_person(root_person, tree_id, apply_privacy)
            parent_spouse = _dtree_format_person(spouse_person, tree_id, apply_privacy)
            if root_node is None and parent_spouse is not None:
                root_node, parent_spouse = parent_spouse, None
            if root_node is not None:
                if parent_spouse is None:
                    parent_spouse = {"name": "", "class": "node", "extra": {}}
                m_str = _dtree_marriage_str(fam, apply_privacy)
                if m_str and "extra" in parent_spouse:
                    parent_spouse["extra"]["marriage_info"] = m_str
                root_node["marriages"] = [
                    {"spouse": parent_spouse, "children": [target_node]}
                ]
                tree_data.append(root_node)
            else:
                tree_data.append(target_node)
        else:
            tree_data.append(target_node)

        ctx["tree_data"] = tree_data

        lifecycle_stations = []
        seen_event_pks = set()

        def append_station(event, title=None):
            if apply_privacy and event.is_confidential:
                return
            place = event.place
            if not place or place.latitude is None or place.longitude is None:
                return
            if event.pk in seen_event_pks:
                return
            seen_event_pks.add(event.pk)
            if event.parsed_date:
                date_str = event.parsed_date.strftime("%d.%m.%Y")
            else:
                date_str = event.raw_date or ""
            lifecycle_stations.append({
                "lat": float(place.latitude),
                "lng": float(place.longitude),
                "title": title or event.event_type_name(),
                "date": date_str,
                "place": place.name,
                "_sort": event.parsed_date,
            })

        for event in combined_events:
            append_station(event)

        for family in person.spousal_families:
            for child_link in family.children.all():
                child = child_link.child
                if not child:
                    continue
                if apply_privacy and child.is_confidential:
                    continue
                child_birth = child.birth_event
                if child_birth:
                    append_station(
                        child_birth,
                        title=f"Geburt eines Kindes ({child.full_name()})",
                    )

        lifecycle_stations.sort(key=lambda s: s.pop("_sort", None) or date.min)
        ctx["lifecycle_stations"] = lifecycle_stations
        ctx["ancestor_map_locations"] = build_ancestor_map_locations(
            person, tree_id, apply_privacy
        )
        story_mentions_for_context(ctx, person)

        return ctx

class IndividualCreateView(LoginRequiredMixin, TreeEditAccessMixin, CreateView):
    model = Individual
    form_class = IndividualForm
    template_name = "genview/individual_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tree_id"] = self.kwargs.get("tree_id")
        return kwargs

    def get_initial(self):
        initial = super().get_initial()
        
        # Prüfen, ob wir explizit einen männlichen Part anlegen (Vater)
        if 'father_of' in self.request.GET or self.request.GET.get('role') == 'husband':
            initial['sex'] = Individual.Sex.MALE
            
        # Prüfen, ob wir explizit einen weiblichen Part anlegen (Mutter)
        elif 'mother_of' in self.request.GET or self.request.GET.get('role') == 'wife':
            initial['sex'] = Individual.Sex.FEMALE
            
        return initial

    def form_valid(self, form):
        tree_id = self.kwargs.get("tree_id")
        relationship_context = self._get_relationship_context(tree_id, form)
        if relationship_context is None:
            return self.form_invalid(form)

        form.instance.gedcom_tree_id = tree_id
        with transaction.atomic():
            response = super().form_valid(form)
            new_person = self.object
            relationship_type, target = relationship_context

            if relationship_type == "parent_family":
                ChildFamilyLink.objects.create(child=new_person, family=target)
            elif relationship_type == "single_parent":
                new_family = Family(gedcom_tree_id=tree_id)
                if target.sex == Individual.Sex.FEMALE:
                    new_family.wife = target
                else:
                    new_family.husband = target
                new_family.save()
                ChildFamilyLink.objects.create(child=new_person, family=new_family)
            elif relationship_type == "partner_of":
                new_family = Family(gedcom_tree_id=tree_id)
                if target.sex == Individual.Sex.MALE:
                    new_family.husband, new_family.wife = target, new_person
                elif target.sex == Individual.Sex.FEMALE:
                    new_family.wife, new_family.husband = target, new_person
                elif new_person.sex == Individual.Sex.MALE:
                    new_family.husband, new_family.wife = new_person, target
                else:
                    new_family.husband, new_family.wife = target, new_person
                new_family.save()
            elif relationship_type in {"father_of", "mother_of"}:
                new_family = Family(gedcom_tree_id=tree_id)
                if relationship_type == "father_of":
                    new_family.husband = new_person
                else:
                    new_family.wife = new_person
                new_family.save()
                ChildFamilyLink.objects.create(child=target, family=new_family)
            elif relationship_type in {"fill_family_husband", "fill_family_wife"}:
                if relationship_type == "fill_family_husband":
                    target.husband = new_person
                else:
                    target.wife = new_person
                target.save()

        messages.success(self.request, _("Person %(name)s erfolgreich angelegt.") % {"name": new_person.full_name()})
        return response

    def _get_relationship_context(self, tree_id, form):
        """Validate and resolve the optional, single relationship workflow."""
        params = self.request.GET
        relationship_ids = {
            key: params.get(key)
            for key in ("parent_family", "single_parent", "partner_of", "father_of", "mother_of", "fill_family")
            if params.get(key)
        }
        if not relationship_ids:
            return (None, None)
        if len(relationship_ids) != 1:
            form.add_error(None, _("Bitte nur einen Beziehungskontext zum Anlegen einer Person verwenden."))
            return None

        relationship_type, object_id = next(iter(relationship_ids.items()))
        model = Family if relationship_type in {"parent_family", "fill_family"} else Individual
        target = model.objects.filter(pk=object_id, gedcom_tree_id=tree_id).first()
        if target is None:
            form.add_error(None, _("Der ausgewählte Beziehungskontext gehört nicht zu diesem Stammbaum oder existiert nicht mehr."))
            return None

        if relationship_type == "fill_family":
            role = params.get("role")
            if role not in {"husband", "wife"}:
                form.add_error(None, _("Für die Familienergänzung muss eine Elternrolle angegeben werden."))
                return None
            if getattr(target, role) is not None:
                form.add_error(None, _("Diese Elternrolle ist in der Familie bereits belegt."))
                return None
            relationship_type = f"fill_family_{role}"
        return relationship_type, target

    def get_success_url(self):
        tree_id = self.kwargs.get("tree_id")
        family_id = self.request.GET.get("parent_family") or self.request.GET.get(
            "fill_family"
        )
        if family_id:
            return reverse_lazy(
                "genview:family-detail",
                kwargs={"tree_id": tree_id, "pk": family_id},
            )
        return reverse_lazy(
            "genview:individual-detail",
            kwargs={"tree_id": tree_id, "pk": self.object.pk},
        )


class IndividualUpdateView(LoginRequiredMixin, TreeEditAccessMixin, UpdateView):
    model = Individual
    form_class = IndividualForm
    template_name = "genview/individual_form.html"

    def get_queryset(self):
        return Individual.objects.filter(gedcom_tree_id=self.kwargs.get("tree_id"))

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tree_id"] = self.kwargs.get("tree_id")
        return kwargs

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, _("Personendaten wurden gespeichert."))  # optional
        return response

    def get_success_url(self):
        return reverse_lazy(
            "genview:individual-detail",
            kwargs={"tree_id": self.object.gedcom_tree_id, "pk": self.object.pk},
        )


class IndividualDeleteView(LoginRequiredMixin, TreeEditAccessMixin, DeleteView):
    model = Individual
    template_name = "genview/individual_confirm_delete.html"

    def get_queryset(self):
        return Individual.objects.filter(gedcom_tree_id=self.kwargs.get("tree_id"))

    def get_success_url(self):
        # Nach dem Löschen leiten wir den Nutzer zurück zur Personen-Liste
        tree_id = self.kwargs.get("tree_id")
        messages.success(self.request, _("Person erfolgreich gelöscht."))
        return reverse_lazy("genview:individual-list", kwargs={"tree_id": tree_id})


class SetTreeStartingIndividualView(LoginRequiredMixin, TreeAdminAccessMixin, View):
    """Tree admin / superuser: set or clear the tree's starting individual."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        tree_id = self.kwargs["tree_id"]
        tree = get_object_or_404(Tree, pk=tree_id)
        person = get_object_or_404(Individual, pk=self.kwargs["pk"], gedcom_tree_id=tree_id)
        action = request.POST.get("action", "set")

        if action == "clear":
            tree.starting_individual = None
            tree.save(update_fields=["starting_individual"])
            messages.success(
                request,
                _("Startperson entfernt. Schnellzugriffe auf die Baumansicht sind deaktiviert."),
            )
        else:
            tree.starting_individual = person
            tree.save(update_fields=["starting_individual"])
            messages.success(
                request,
                _("„%(name)s“ ist jetzt die Startperson für diesen Stammbaum.")
                % {"name": person.full_name()},
            )

        return redirect(
            "genview:individual-detail",
            tree_id=tree_id,
            pk=person.pk,
        )


class IndividualSearchView(TreeAccessMixin, ListView):
    """
    Listet Personen und filtert nach dem Suchbegriff `q`.
    Der Suchbegriff wird in mehreren Feldern geprüft:
      * gedcom_id
      * given_name, surname, name_prefix, name_suffix
      * sex (Anzeige von MALE/FEMALE/UNKNOWN)
    """

    model = Individual
    template_name = "genview/individual_list.html"  # das gleiche Template wie zuvor
    context_object_name = "people"
    paginate_by = 25
    ordering = ["surname", "given_name"]

    # ------------------------------------------------------------------
    # Form im Kontext bereitstellen (für das Eingabefeld)
    # ------------------------------------------------------------------
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["search_form"] = IndividualSearchForm(self.request.GET)
        ctx["search_query"] = self.request.GET.get("q", "").strip()
        return ctx

    # ------------------------------------------------------------------
    # QuerySet filtern – case-insensitive, mehrere Felder
    # ------------------------------------------------------------------
    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        qs = Individual.objects.filter(gedcom_tree_id=tree_id).order_by(*self.ordering)
        query = self.request.GET.get("q", "").strip()

        if query:
            # Wir splitten nach Leerzeichen, damit mehrere Begriffe möglich sind
            terms = query.split()
            for term in terms:
                qs = qs.filter(
                    Q(gedcom_id__icontains=term)
                    | Q(given_name__icontains=term)
                    | Q(surname__icontains=term)
                    | Q(name_prefix__icontains=term)
                    | Q(name_suffix__icontains=term)
                    | Q(sex__iexact=term.upper())
                    | Individual.title_search_q(term)
                )
        return apply_privacy_to_individual_qs(qs, self.get_apply_privacy())


class IndividualSearchAjaxView(TreeAccessMixin, ListView):
    model = Individual
    paginate_by = 25
    ordering = ["surname", "given_name"]

    def get_queryset(self):
        # 1. SECURITY FIX: Lock the base queryset to the current tree FIRST
        tree_id = self.kwargs.get("tree_id")
        qs = Individual.objects.filter(gedcom_tree_id=tree_id).order_by(*self.ordering)

        # 2. Apply the search query terms
        query = self.request.GET.get("q", "").strip()
        if query:
            terms = query.split()
            for term in terms:
                qs = qs.filter(
                    Q(gedcom_id__icontains=term)
                    | Q(given_name__icontains=term)
                    | Q(surname__icontains=term)
                    | Q(name_prefix__icontains=term)
                    | Q(name_suffix__icontains=term)
                    | Q(sex__iexact=term.upper())
                    | Individual.title_search_q(term)
                )
        return apply_privacy_to_individual_qs(qs, self.get_apply_privacy())

    def render_to_response(self, context, **response_kwargs):
        """
        Rückgabe eines JSON-Objektes:
        {
            "table":    "<tbody>…</tbody>",
            "pager":    "<nav>…</nav>"
        }
        """
        # Add our custom search query variable directly into the main context
        context["search_query"] = self.request.GET.get("q", "").strip()

        # TEMPLATE FIX: Pass the ENTIRE context dictionary to render_to_string.
        # This ensures your fragments have access to 'tree_id', 'user', etc.
        table_html = render_to_string(
            "genview/_individual_table.html",
            context,
            request=self.request,
        )
        pager_html = render_to_string(
            "genview/_individual_pager.html",
            context,
            request=self.request,
        )

        return JsonResponse({"table": table_html, "pager": pager_html})


class IndividualAddExistingMediaView(LoginRequiredMixin, TreeEditAccessMixin, FormView):
    template_name = "genview/add_existing_media.html"
    form_class = AddExistingMediaForm

    def dispatch(self, request, *args, **kwargs):
        # Wir laden die Familie direkt am Anfang, damit wir sie in allen Methoden griffbereit haben
        self.tree_id = self.kwargs.get("tree_id")
        self.individual = get_object_or_404(Individual, pk=self.kwargs.get("person_pk"), gedcom_tree_id=self.tree_id)
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        tree_id = self.kwargs.get("tree_id")
        kwargs['tree'] = get_object_or_404(Tree, pk=tree_id)
        kwargs['target_obj'] = self.individual  # Übergibt die Person
        return kwargs

    def form_valid(self, form):
        # Die ausgewählten Medien holen
        selected_media = form.cleaned_data['media_objects']
        
        # Die Medien mit der Person verknüpfen
        self.individual.media_objects.add(*selected_media)
        
        messages.success(self.request, _("%(count)s Medien erfolgreich mit der Person verknüpft.") % {"count": selected_media.count()})
        
        # 🔥 WICHTIG: Die FormView erwartet als Return das super(), 
        # welches dann automatisch zu get_success_url() weiterleitet.
        return super().form_valid(form)
    def get_success_url(self) -> str:
        # Zurück zur Personen-Detailseite
        return reverse('genview:individual-detail', kwargs={'tree_id': self.kwargs['tree_id'], 'pk': self.individual.pk})

# ----------------------------------------------------------------------
# 3️⃣ Families
# ----------------------------------------------------------------------


class FamilyListView(TreeAccessMixin, SortableListViewMixin, FilterableListViewMixin, ListView):
    model = Family
    template_name = "genview/family_list.html"
    context_object_name = "families"
    paginate_by = 25

    # --- Die Konfiguration für das Sortier-Mixin ---
    # Wir fügen 'children_count' zu den sortierbaren Feldern hinzu!
    sortable_fields = ['husband__surname', 'wife__surname', 'annotated_marriage_date', 'children_count']
    default_sort_field = 'husband__surname'
    default_sort_dir = 'asc'

    search_fields = [
        'husband__given_name', 'husband__surname', 
        'husband__alternative_names__surname', 
        'wife__given_name', 'wife__surname',
        'wife__alternative_names__surname'     
    ]

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        
        # 1. Die Subquery für das Heiratsdatum bauen
        marriage_date_sq = Event.objects.filter(
            family_id=OuterRef('pk'),
            event_type__tag='MARR'
        ).values('parsed_date')[:1]

        # Das Basis-Queryset für das Prefetching im Template
        marriage_qs = Event.objects.filter(event_type__tag='MARR').select_related('event_type')

        # 2. Basis-QuerySet aufbauen und ALLE Annotationen mitgeben
        qs = Family.objects.filter(
            gedcom_tree_id=tree_id
        ).select_related(
            'husband', 'wife'
        ).annotate(
            # Annotation 1: Virtuelle Spalte für das Heiratsdatum
            annotated_marriage_date=Subquery(marriage_date_sq),
            # Annotation 2: Deine bisherige Logik für die Anzahl der Kinder
            children_count=Count("children")
        ).prefetch_related(
            Prefetch("events", queryset=marriage_qs, to_attr="marriage_events"),
            "entity_tags",
        )

        # 3. Filter anwenden (aus deinem Mixin)
        filters = self.get_queryset_filters()
        if filters:
            qs = qs.filter(filters)

        # 4. Sortierung anwenden (aus deinem Mixin)
        ordering = self.get_ordering()
        if ordering:
            if ordering.startswith('-'):
                field_name = ordering[1:]
                qs = qs.order_by(F(field_name).desc(nulls_last=True))
            else:
                qs = qs.order_by(F(ordering).asc(nulls_last=True))
        else:
            # Fallback-Sortierung, falls kein Mixin-Ordering greift
            qs = qs.order_by("gedcom_id")

        qs = apply_privacy_to_family_qs(qs, self.get_apply_privacy(), tree_id)
        return qs.distinct()


class FamilyDetailView(TreeAccessMixin, DetailView):
    """
    Detail-Ansicht einer Familie.
    - `husband` und `wife` werden bereits über `select_related` geladen.
    - Kinder über ein Prefetch, das das `relationship_type` mitliefert.
    - Events und Media-Objects werden ebenfalls vorgeholt, damit im Template
      keine extra DB-Queries entstehen.
    """

    model = Family
    template_name = "genview/family_detail.html"
    context_object_name = "family"

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        return (
            Family.objects.filter(gedcom_tree_id=tree_id)
            .select_related("husband", "wife")
            .prefetch_related(
                "entity_tags",
                # 1. Kinder-Links inkl. zugehörigem Child-Individual
                # 🔥 UPDATE: Wir hängen hier direkt .prefetch_related("child__media_objects") an, 
                # damit Django für alle gefundenen Kinder sofort auch deren Bilder lädt!
                Prefetch(
                    "children",
                    queryset=ChildFamilyLink.objects.select_related("child").prefetch_related("child__media_objects"),
                ),
                
                # 2. Familien-Ereignisse (Heirat, Scheidung, …)
                Prefetch(
                    "events",
                    queryset=Event.objects.filter(event_type__is_visible=True)
                    .select_related("event_type", "place")
                    .prefetch_related("entity_tags")
                    .order_by(F("parsed_date").asc(nulls_last=True), "pk"),
                ),
                
                # 3. Medien-Objekte, die an die Familie selbst gebunden sind
                Prefetch("media_objects", queryset=MediaObject.objects.all()),
                
                # ==========================================
                # 🔥 NEU: 4. Bilder für Vater und Mutter vorab laden!
                # Da husband und wife oben per select_related geladen werden, 
                # reicht hier der einfache String-Pfad.
                # ==========================================
                "husband__media_objects",
                "wife__media_objects",
                # ==========================================
                # 🔥 NEU: Großeltern und deren Profilbilder vorab laden!
                # ==========================================
                "husband__parental_families__family__husband__media_objects",
                "husband__parental_families__family__wife__media_objects",
                "wife__parental_families__family__husband__media_objects",
                "wife__parental_families__family__wife__media_objects",
            )
            .order_by("-id")
        )

    # -----------------------------------------------------------------
    # Security Check for Data Privacy
    # -----------------------------------------------------------------
    def get_object(self, queryset=None):
        # Object is tree-scoped via get_queryset(); privacy still applies below.
        family = super().get_object(queryset)

        # 2. Nutze die neue Helfermethode aus unserem Mixin (Variante 1 von vorhin)
        apply_privacy = self.get_apply_privacy()

        # 3. Die IDOR-Sperre: Wenn Datenschutz gilt UND die Person vertraulich ist:
        if apply_privacy and family.is_confidential:
            # Django bricht sofort ab und liefert eine saubere "403 Forbidden" Seite aus
            raise PermissionDenied(
                "Diese Familie unterliegt den Datenschutzrichtlinien. "
                "Sie haben keine Berechtigung, diese Detailseite aufzurufen."
            )

        # 4. Nur wenn alles okay ist, wird die Person an die View/das Template übergeben
        return family


    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tree_id"] = self.kwargs.get("tree_id")
        apply_privacy = ctx.get("apply_privacy", False)

        family = self.object

        # ==========================================
        # 🔥 NEU: Großeltern-Variablen für das Template vorbereiten
        # ==========================================
        ctx['husband_father'] = _visible_relative(
            family.husband.father if family.husband else None, apply_privacy
        )
        ctx['husband_mother'] = _visible_relative(
            family.husband.mother if family.husband else None, apply_privacy
        )
        ctx['wife_father'] = _visible_relative(
            family.wife.father if family.wife else None, apply_privacy
        )
        ctx['wife_mother'] = _visible_relative(
            family.wife.mother if family.wife else None, apply_privacy
        )

        spouse_ids = [pk for pk in (family.husband_id, family.wife_id) if pk]
        child_ids = [
            link.child_id for link in family.children.all() if link.child_id
        ]
        family_event_qs = Event.objects.filter(event_type__is_visible=True).filter(
            Q(family=family)
            | Q(
                family__isnull=True,
                individual_id__in=spouse_ids,
                event_type__category__in=[
                    EventType.Category.FAMILY,
                    EventType.Category.BOTH,
                ],
            )
            | Q(
                family__isnull=True,
                individual_id__in=child_ids,
                event_type__tag="BIRT",
            )
        ).select_related("event_type", "place", "individual").prefetch_related(
            "entity_tags"
        ).order_by(
            F("parsed_date").asc(nulls_last=True), "pk"
        )
        ctx["family_events"] = apply_privacy_to_event_qs(
            family_event_qs, apply_privacy, ctx["tree_id"]
        )

        family_events = list(ctx["family_events"])
        family_query = f"?family={family.pk}"
        can_edit = ctx.get("can_edit")
        can_manage_events = ctx.get("can_manage_events")
        for ev in family_events:
            is_birth = getattr(ev.event_type, "tag", None) == "BIRT"
            ev.can_mutate = bool(
                can_manage_events
                or (can_edit and (ev.family_id or is_birth))
            )
            ev.chronicle_edit_url = reverse(
                "genview:event-edit",
                kwargs={"tree_id": ctx["tree_id"], "pk": ev.pk},
            ) + family_query
            ev.chronicle_delete_url = reverse(
                "genview:event-delete",
                kwargs={"tree_id": ctx["tree_id"], "pk": ev.pk},
            ) + family_query
        ctx["family_events"] = family_events
        ctx["child_ids_with_birth"] = {
            ev.individual_id
            for ev in family_events
            if ev.individual_id
            and ev.event_type_id
            and getattr(ev.event_type, "tag", None) == "BIRT"
        }
        event_ids = [ev.pk for ev in family_events]
        family_media = _visible_media_qs(
            MediaObject.objects.filter(gedcom_tree_id=ctx["tree_id"])
            .filter(Q(families=family) | Q(events__pk__in=event_ids))
            .distinct(),
            apply_privacy,
            ctx["tree_id"],
        )
        ctx["family_photos"] = family_media.filter(category=MediaObject.Category.PHOTO)
        ctx["family_documents"] = family_media.filter(
            category=MediaObject.Category.DOCUMENT
        )
        story_mentions_for_context(ctx, family)

        return ctx


class FamilyCreateView(LoginRequiredMixin, TreeEditAccessMixin, CreateView):
    model = Family
    form_class = FamilyForm
    template_name = "genview/family_form.html"

    def get_form_kwargs(self):
        # Holt die Standard-Argumente (wie instance, data etc.)
        kwargs = super().get_form_kwargs()
        # Packt unsere tree_id aus der URL mit dazu!
        kwargs["tree_id"] = self.kwargs.get("tree_id")
        return kwargs

    def form_valid(self, form):
        form.instance.gedcom_tree_id = self.kwargs.get("tree_id")
        messages.success(self.request, _("Familie angelegt."))
        return super().form_valid(form)

    def get_success_url(self):
        return reverse_lazy(
            "genview:family-detail",
            kwargs={"tree_id": self.object.gedcom_tree_id, "pk": self.object.pk},
        )


class FamilyUpdateView(LoginRequiredMixin, TreeEditAccessMixin, UpdateView):
    model = Family
    form_class = FamilyForm
    template_name = "genview/family_form.html"

    def get_queryset(self):
        return Family.objects.filter(gedcom_tree_id=self.kwargs.get("tree_id"))

    def get_form_kwargs(self):
        # Holt die Standard-Argumente (wie instance, data etc.)
        kwargs = super().get_form_kwargs()
        # Packt unsere tree_id aus der URL mit dazu!
        kwargs["tree_id"] = self.kwargs.get("tree_id")
        return kwargs

    def form_valid(self, form):
        messages.success(self.request, _("Familie wurde aktualisiert."))
        return super().form_valid(form)

    def get_success_url(self):
        return reverse_lazy(
            "genview:family-detail",
            kwargs={"tree_id": self.object.gedcom_tree_id, "pk": self.object.pk},
        )


class FamilyDeleteView(LoginRequiredMixin, TreeEditAccessMixin, DeleteView):
    model = Family
    template_name = "genview/family_confirm_delete.html"

    def get_queryset(self):
        return Family.objects.filter(gedcom_tree_id=self.kwargs.get("tree_id"))

    def get_success_url(self):
        tree_id = self.kwargs.get("tree_id")
        messages.success(self.request, _("Familie und zugehörige Verknüpfungen erfolgreich gelöscht."))
        # Nutzer nach dem Löschen zur Familien-Übersicht (oder Stammbaum) zurückschicken
        return reverse_lazy("genview:family-list", kwargs={"tree_id": tree_id})


class FamilyAddExistingMediaView(LoginRequiredMixin, TreeEditAccessMixin, FormView):
    template_name = "genview/add_existing_media.html"
    form_class = AddExistingMediaForm

    def dispatch(self, request, *args, **kwargs):
        # Wir laden die Familie direkt am Anfang, damit wir sie in allen Methoden griffbereit haben
        self.tree_id = self.kwargs.get("tree_id")
        self.family = get_object_or_404(Family, pk=self.kwargs.get("family_pk"), gedcom_tree_id=self.tree_id)
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['tree'] = get_object_or_404(Tree, pk=self.tree_id)
        
        # 🔥 HIER WICHTIG: Wir übergeben die Familie an das Formular, 
        # damit bereits verknüpfte Bilder im Dropdown ausgeblendet werden!
        kwargs['target_obj'] = self.family 
        return kwargs

    def form_valid(self, form):
        # Die ausgewählten Medien holen
        selected_media = form.cleaned_data['media_objects']
        
        # Die Medien mit der Familie verknüpfen
        self.family.media_objects.add(*selected_media)
        
        messages.success(self.request, _("%(count)s Medien erfolgreich mit der Familie verknüpft.") % {"count": selected_media.count()})
        
        # 🔥 WICHTIG: Die FormView erwartet als Return das super(), 
        # welches dann automatisch zu get_success_url() weiterleitet.
        return super().form_valid(form)

    def get_success_url(self):
        # Der saubere Redirect zurück zur Familien-Detailseite
        return reverse('genview:family-detail', kwargs={'tree_id': self.tree_id, 'pk': self.family.pk})
# ----------------------------------------------------------------------
#  4️⃣ Kind-zu-Familie-Link – hinzufügen / bearbeiten
# ----------------------------------------------------------------------

class ChildFamilyLinkCreateView(LoginRequiredMixin, TreeEditAccessMixin, CreateView):
    model = ChildFamilyLink
    form_class = ChildFamilyLinkForm
    template_name = "genview/childfamilylink_form.html"

    def dispatch(self, request, *args, **kwargs):
        self.family = None
        tree_id = kwargs.get("tree_id")
        family_pk = kwargs.get("family_pk") or request.GET.get("family")
        if family_pk:
            self.family = get_object_or_404(
                Family, pk=family_pk, gedcom_tree_id=tree_id
            )
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        return ChildFamilyLink.objects.filter(family__gedcom_tree_id=tree_id)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tree_id"] = self.kwargs.get("tree_id")
        kwargs["family"] = self.family
        return kwargs

    def get_initial(self):
        initial = super().get_initial()
        if self.family:
            initial["family"] = self.family.pk
        return initial

    def form_valid(self, form):
        messages.success(self.request, _("Kind mit der Familie verknüpft."))
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["family"] = self.family
        return ctx

    def get_success_url(self):
        return reverse_lazy(
            "genview:family-detail",
            kwargs={"tree_id": self.kwargs.get("tree_id"), "pk": self.object.family.pk},
        )


class ChildFamilyLinkDeleteView(LoginRequiredMixin, TreeEditAccessMixin, DeleteView):
    model = ChildFamilyLink
    template_name = "genview/childfamilylink_confirm_delete.html"

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        return ChildFamilyLink.objects.filter(family__gedcom_tree_id=tree_id)

    def get_success_url(self):
        tree_id = self.kwargs.get("tree_id")
        family_pk = self.object.family_id
        messages.success(
            self.request,
            _("Kind wurde aus der Familie entfernt. Die Person selbst bleibt erhalten."),
        )
        return reverse_lazy(
            "genview:family-detail",
            kwargs={"tree_id": tree_id, "pk": family_pk},
        )


FAMILY_SPOUSE_ROLES = {
    "husband": _("Ehemann"),
    "wife": _("Ehefrau"),
}


class FamilyUnlinkSpouseView(LoginRequiredMixin, TreeEditAccessMixin, TemplateView):
    """Remove husband or wife from a family without deleting the person."""

    template_name = "genview/family_unlink_spouse.html"
    http_method_names = ["get", "post"]

    def dispatch(self, request, *args, **kwargs):
        tree_id = kwargs.get("tree_id")
        self.role = kwargs.get("role")
        if self.role not in FAMILY_SPOUSE_ROLES:
            raise Http404()
        self.family = get_object_or_404(
            Family, pk=kwargs.get("family_pk"), gedcom_tree_id=tree_id
        )
        self.person = getattr(self.family, self.role)
        if self.person is None:
            messages.info(
                request,
                _("Diese Familie hat derzeit keinen %(role)s.")
                % {"role": FAMILY_SPOUSE_ROLES[self.role]},
            )
            return redirect(
                "genview:family-detail", tree_id=tree_id, pk=self.family.pk
            )
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["family"] = self.family
        ctx["person"] = self.person
        ctx["role"] = self.role
        ctx["role_label"] = FAMILY_SPOUSE_ROLES[self.role]
        return ctx

    def post(self, request, *args, **kwargs):
        setattr(self.family, self.role, None)
        self.family.save(update_fields=[self.role])
        messages.success(
            request,
            _("%(person)s wurde als %(role)s aus der Familie entfernt.")
            % {
                "person": self.person.full_name(),
                "role": FAMILY_SPOUSE_ROLES[self.role],
            },
        )
        return redirect(
            "genview:family-detail",
            tree_id=self.kwargs.get("tree_id"),
            pk=self.family.pk,
        )


class FamilyAssignSpouseView(LoginRequiredMixin, TreeEditAccessMixin, FormView):
    """Attach an existing person as husband or wife of a family."""

    template_name = "genview/family_assign_spouse.html"
    form_class = FamilyAssignSpouseForm

    def dispatch(self, request, *args, **kwargs):
        tree_id = kwargs.get("tree_id")
        self.role = kwargs.get("role")
        if self.role not in FAMILY_SPOUSE_ROLES:
            raise Http404()
        self.family = get_object_or_404(
            Family, pk=kwargs.get("family_pk"), gedcom_tree_id=tree_id
        )
        if getattr(self.family, self.role_id_attr()):
            messages.info(
                request,
                _("Diese Familie hat bereits einen %(role)s.")
                % {"role": FAMILY_SPOUSE_ROLES[self.role]},
            )
            return redirect(
                "genview:family-detail", tree_id=tree_id, pk=self.family.pk
            )
        return super().dispatch(request, *args, **kwargs)

    def role_id_attr(self):
        return f"{self.role}_id"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tree_id"] = self.kwargs.get("tree_id")
        kwargs["family"] = self.family
        kwargs["role"] = self.role
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["family"] = self.family
        ctx["role"] = self.role
        ctx["role_label"] = FAMILY_SPOUSE_ROLES[self.role]
        return ctx

    def form_valid(self, form):
        person = form.cleaned_data["individual"]
        setattr(self.family, self.role, person)
        self.family.save(update_fields=[self.role])
        messages.success(
            self.request,
            _("%(person)s wurde als %(role)s mit der Familie verknüpft.")
            % {
                "person": person.full_name(),
                "role": FAMILY_SPOUSE_ROLES[self.role],
            },
        )
        return super().form_valid(form)

    def get_success_url(self):
        return reverse(
            "genview:family-detail",
            kwargs={
                "tree_id": self.kwargs.get("tree_id"),
                "pk": self.family.pk,
            },
        )


# ----------------------------------------------------------------------
# 8️⃣ Media
# ----------------------------------------------------------------------


class ProtectedMediaFileView(TreeAccessMixin, DetailView):
    """
    Acts as a secure tunnel to serve media files ONLY if the user
    has access to the specific family tree.
    """

    model = MediaObject

    def get_queryset(self):
        # SECURITY FIX: Ensure the requested media belongs to this tree
        tree_id = self.kwargs.get("tree_id")
        return MediaObject.objects.filter(gedcom_tree_id=tree_id)

    @xframe_options_sameorigin
    def get(self, request, *args, **kwargs):
        # 1. get_object() automatically applies the get_queryset() filter
        # and the TreeAccessMixin automatically checks basic tree access.
        media_obj = self.get_object()

        # ---------------------------------------------------------
        # 🔒 2. DATENSCHUTZ-PRÜFUNG (NEU)
        # ---------------------------------------------------------
        apply_privacy = self.get_apply_privacy()

        if apply_privacy and media_obj.is_confidential:
            # Blockiert den Download mit einem 403 Forbidden Fehler
            raise PermissionDenied("Dieses Dokument enthält vertrauliche Daten und wurde aus Datenschutzgründen gesperrt.")
        
        if apply_privacy and media_obj.is_private:
            # Blockiert den Download mit einem 403 Forbidden Fehler
            raise PermissionDenied("Dieses Dokument enthält vertrauliche Daten und wurde aus Datenschutzgründen gesperrt.")
                
        # ---------------------------------------------------------

        # -------------------------------------------------------------
        # 3. Welches File soll ausgeliefert werden? --------------------
        #   * Ohne `size`-Parameter → Original-File
        #   * Mit `size=mini|small` → entsprechendes Thumbnail
        # -------------------------------------------------------------
        size = self.kwargs.get("size")          # z. B. "mini" oder "small"

        if size in ("mini", "small"):
            # ----- Thumbnail prüfen/erzeugen -----------------------
            thumb_field = getattr(media_obj, f"thumb_{size}")

            # Falls das Thumbnail noch nicht existiert, on-the-fly erzeugen
            if not thumb_field or not thumb_field.name:
                try:
                    generate_thumbnail_for_instance(media_obj, size)
                    # Nach dem Schreiben das Feld neu aus der DB holen,
                    # sonst hat das Model noch keinen Namen.
                    media_obj.refresh_from_db(fields=[f"thumb_{size}"])
                    thumb_field = getattr(media_obj, f"thumb_{size}")
                except Exception as exc:
                    # Thumbnail-Erstellung schlug fehl → 404 zurückgeben
                    raise Http404(f"Thumbnail-Erstellung fehlgeschlagen: {exc}")

            # Pfad des Thumbnails verwenden
            if not thumb_field or not thumb_field.name:
                raise Http404("Thumbnail nicht gefunden.")
            file_path = Path(media_obj.file.storage.path(thumb_field.name))
        else:
            # ----- Original-Datei ---------------------------------
            if not media_obj.file or not os.path.exists(media_obj.file.path):
                raise Http404("Datei nicht gefunden.")
            file_path = Path(media_obj.file.path)

        # -------------------------------------------------------------
        # 4️⃣  Datei existiert? → FileResponse zurückgeben
        # -------------------------------------------------------------
        if not file_path.exists():
            raise Http404("Datei nicht gefunden.")

        # richtiger MIME-Typ (bspw. image/jpeg, application/pdf)
        mime_type, _ = mimetypes.guess_type(str(file_path))
        mime_type = mime_type or "application/octet-stream"

        file_handle = open(file_path, "rb")
        response = FileResponse(file_handle, content_type=mime_type)

        # Inline for images and PDFs (embed in gallery/detail); attachment for other types.
        safe_name = file_path.name.replace('"', "")
        if mime_type.startswith("image/") or mime_type == "application/pdf":
            response["Content-Disposition"] = f'inline; filename="{safe_name}"'
        else:
            response["Content-Disposition"] = f'attachment; filename="{safe_name}"'

        response["Cache-Control"] = "private, max-age=3600"
        response["X-Content-Type-Options"] = "nosniff"
        return response


MEDIA_GALLERY_SORT_FIELDS = ("title", "category", "is_portrait", "id")
MEDIA_GALLERY_DEFAULT_SORT = "title"
MEDIA_GALLERY_STATE_FIELDS = ("q", "category", "faces", "links", "sort", "dir", "page")


def _media_gallery_ordering(request):
    sort_field = request.GET.get("sort", MEDIA_GALLERY_DEFAULT_SORT)
    if sort_field not in MEDIA_GALLERY_SORT_FIELDS:
        sort_field = MEDIA_GALLERY_DEFAULT_SORT
    return f"-{sort_field}" if request.GET.get("dir", "asc") == "desc" else sort_field


def _media_gallery_queryset(request, tree_id, apply_privacy, *, ordering):
    """The visible, filtered media set used by the gallery and its navigator."""
    qs = MediaObject.objects.filter(gedcom_tree_id=tree_id)
    search_query = request.GET.get("q", "").strip()
    if search_query:
        qs = qs.filter(
            Q(title__icontains=search_query)
            | Q(description__icontains=search_query)
            | Q(individuals__given_name__icontains=search_query)
            | Q(individuals__surname__icontains=search_query)
        )
    category = request.GET.get("category", "").strip()
    if category:
        qs = qs.filter(category=category)
    qs = qs.distinct()

    if request.GET.get("faces", "").strip() == "unlinked":
        qs = qs.filter(facetags__individual__isnull=True).distinct()

    if request.GET.get("links", "").strip() == "unlinked":
        media_pk = OuterRef("pk")
        qs = qs.filter(
            ~Exists(MediaObject.individuals.through.objects.filter(mediaobject_id=media_pk)),
            ~Exists(MediaObject.families.through.objects.filter(mediaobject_id=media_pk)),
            ~Exists(MediaObject.events.through.objects.filter(mediaobject_id=media_pk)),
            ~Exists(MediaObject.places.through.objects.filter(mediaobject_id=media_pk)),
            ~Exists(MediaObject.sources.through.objects.filter(mediaobject_id=media_pk)),
        )
    # A primary-key tie-breaker keeps next/previous navigation stable when
    # several media records have the same title or category.
    return apply_privacy_to_media_qs(qs.order_by(ordering, "pk"), apply_privacy, tree_id)


def _media_gallery_state(request, *, include_marker: bool) -> str:
    """Preserve only the gallery controls; never forward arbitrary query data."""
    params = {}
    for name in MEDIA_GALLERY_STATE_FIELDS:
        value = request.GET.get(name, "").strip()
        if value:
            params[name] = value
    if params.get("sort") not in MEDIA_GALLERY_SORT_FIELDS:
        params["sort"] = MEDIA_GALLERY_DEFAULT_SORT
    if params.get("dir") not in ("asc", "desc"):
        params["dir"] = "asc"
    if params.get("faces") != "unlinked":
        params.pop("faces", None)
    if params.get("links") != "unlinked":
        params.pop("links", None)
    if params.get("page"):
        try:
            if int(params["page"]) < 1:
                params.pop("page")
        except ValueError:
            params.pop("page")
    if include_marker:
        params["gallery"] = "1"
    return urlencode(params)


class MediaObjectDetailView(TreeAccessMixin, DetailView):
    model = MediaObject
    template_name = "genview/mediaobject_detail.html"
    context_object_name = "media"

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        return MediaObject.objects.filter(gedcom_tree_id=tree_id).prefetch_related(
            "entity_tags",
            "individuals",
            "families__husband",
            "families__wife",
            "sources",
            "places",
            "events__individual",
            "events__family__husband",
            "events__family__wife"
        )
    
    # -----------------------------------------------------------------
    # Security Check for Data Privacy
    # -----------------------------------------------------------------
    def get_object(self, queryset=None):
        media = super().get_object(queryset)
        apply_privacy = self.get_apply_privacy()

        # IDOR & Privacy Sperre
        if apply_privacy and (media.is_confidential or media.is_private):
            raise PermissionDenied(
                "Dieses Medium unterliegt den Datenschutzrichtlinien. "
                "Sie haben keine Berechtigung, diese Detailseite aufzurufen."
            )
        
        return media


    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # Lade die Tags inklusive der verknüpften Personen für das Frontend
        ctx['tags'] = self.object.facetags.select_related('individual', 'suggested_individual')
        ctx['document_suggestions'] = self.object.document_suggestions.filter(
            status=DocumentExtractionSuggestion.Status.PENDING
        ).select_related('individual', 'place')
        
        # ACHTUNG: Bei sehr großen Bäumen (Tausende Personen) sollte das im 
        # Frontend perspektivisch durch ein AJAX-Suchfeld (Select2) ersetzt werden!
        inds = Individual.objects.filter(gedcom_tree_id=self.kwargs.get("tree_id"))
        inds = apply_privacy_to_individual_qs(inds, self.get_apply_privacy())
        ctx["individuals"] = inds.only("id", "given_name", "surname")
        if self.request.GET.get("gallery") == "1":
            tree_id = self.kwargs["tree_id"]
            state = _media_gallery_state(self.request, include_marker=True)
            visible_ids = list(
                _media_gallery_queryset(
                    self.request,
                    tree_id,
                    self.get_apply_privacy(),
                    ordering=_media_gallery_ordering(self.request),
                ).values_list("pk", flat=True)
            )
            try:
                position = visible_ids.index(self.object.pk)
            except ValueError:
                # The medium may have changed since the gallery was opened.
                # Do not expose a neighbour from a set that does not contain it.
                position = None
            if position is not None:
                detail_url = lambda pk: (
                    f"{reverse('genview:media-detail', kwargs={'tree_id': tree_id, 'pk': pk})}?{state}"
                )
                ctx["gallery_position"] = position + 1
                ctx["gallery_total"] = len(visible_ids)
                if position:
                    ctx["gallery_previous_url"] = detail_url(visible_ids[position - 1])
                if position + 1 < len(visible_ids):
                    ctx["gallery_next_url"] = detail_url(visible_ids[position + 1])
                list_state = _media_gallery_state(self.request, include_marker=False)
                list_url = reverse("genview:media-list", kwargs={"tree_id": tree_id})
                ctx["gallery_return_url"] = (
                    f"{list_url}?{list_state}" if list_state else list_url
                )
        
        return ctx
    
    # -------------------------------------------------
    # POST – Router für Aktionen
    # -------------------------------------------------
    def post(self, request, *args, **kwargs):
        # GET stays readable for public/viewer access; mutations need EDITOR/ADMIN.
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not user_can_edit_tree(request.user, self.kwargs.get("tree_id")):
            raise PermissionDenied(
                "Nur Editoren und Admins dürfen Medien bearbeiten oder OCR/Gesichtserkennung ausführen."
            )

        media = self.get_object()

        if "detect" in request.POST:
            if not feature_enabled(FEATURE_FACE_RECOGNITION):
                raise Http404()
            if not Tree.objects.filter(
                pk=self.kwargs.get("tree_id"), face_recognition_consent=True
            ).exists():
                messages.error(
                    request,
                    _("Für diesen Stammbaum wurde keine Einwilligung zur Gesichtserkennung erteilt."),
                )
                return redirect(request.path)
            return self._handle_detection(request, media)
        elif "assign" in request.POST:
            return self._handle_assignment(request, media)
        elif "ocr" in request.POST:
            if not feature_enabled(FEATURE_OCR):
                raise Http404()
            return self._handle_ocr(request, media)
        elif "parse_suggestions" in request.POST:
            if not feature_enabled(FEATURE_OCR):
                raise Http404()
            return self._handle_parse_suggestions(request, media)
        elif "accept_doc_suggestion" in request.POST:
            if not feature_enabled(FEATURE_OCR):
                raise Http404()
            return self._handle_doc_suggestion_action(request, media, accept=True)
        elif "reject_doc_suggestion" in request.POST:
            if not feature_enabled(FEATURE_OCR):
                raise Http404()
            return self._handle_doc_suggestion_action(request, media, accept=False)
        elif "create_portrait" in request.POST:
            return self._handle_create_portrait(request, media)
        elif "colorize" in request.POST:
            if not feature_enabled(FEATURE_COLORIZE):
                raise Http404()
            return self._handle_colorize(request, media)

        return redirect(request.path)
    
    def _handle_ocr(self, request, media):
        from .ocr_client import extract_text_via_api

        if not media.file or not media.file.name:
            messages.error(request, _("Keine Datei vorhanden."))
            return redirect(request.path)

        response = extract_text_via_api(media.file.path)

        if response["error"]:
            messages.error(request, _("OCR-Fehler: %(detail)s") % {"detail": response["error"]})
            return redirect(request.path)

        text = response["text"]
        if not text or not text.strip():
            messages.info(request, _("Kein Text erkannt. Der bisher extrahierte Text bleibt erhalten."))
            return redirect(request.path)

        media.extracted_text = text
        media.save()
        messages.success(request, _("Text erfolgreich extrahiert."))
        return redirect(request.path)

    def _handle_parse_suggestions(self, request, media):
        from .document_intelligence import extract_document_suggestions

        if not (media.extracted_text or "").strip():
            messages.warning(
                request,
                _("Zuerst OCR-Text extrahieren, dann Vorschläge erzeugen."),
            )
            return redirect(request.path)

        tree_id = self.kwargs.get("tree_id")
        created = extract_document_suggestions(media, tree_id)
        if created:
            messages.success(
                request,
                _("%(count)s Ereignis-Vorschlag/Vorschläge erzeugt.") % {"count": len(created)},
            )
        else:
            messages.info(
                request,
                _("Keine erkennbaren Ereignisse im Text gefunden."),
            )
        return redirect(request.path)

    def _handle_doc_suggestion_action(self, request, media, accept: bool):
        from .document_intelligence import apply_document_suggestion

        suggestion_id = request.POST.get("suggestion_id")
        suggestion = get_object_or_404(
            DocumentExtractionSuggestion,
            pk=suggestion_id,
            media=media,
            status=DocumentExtractionSuggestion.Status.PENDING,
        )
        tree_id = self.kwargs.get("tree_id")
        if accept:
            try:
                event = apply_document_suggestion(suggestion, tree_id)
                messages.success(
                    request,
                    _("Ereignis „%(etype)s“ erstellt und mit dem Dokument verknüpft.")
                    % {"etype": event.event_type.name},
                )
            except ValueError as exc:
                messages.error(request, str(exc))
        else:
            suggestion.status = DocumentExtractionSuggestion.Status.REJECTED
            suggestion.save(update_fields=["status", "updated_at"])
            messages.info(request, _("Vorschlag abgelehnt."))
        return redirect(request.path)

    def _handle_create_portrait(self, request, media):
        from .utils import create_portrait_from_crop

        if not media.is_image or not media.file:
            messages.error(request, _("Nur Bilddateien können als Portrait zugeschnitten werden."))
            return redirect(request.path)

        individual_id = request.POST.get("individual_id")
        if not individual_id:
            messages.warning(request, _("Bitte eine Person auswählen."))
            return redirect(request.path)

        tree_id = self.kwargs.get("tree_id")
        individual = get_object_or_404(
            Individual, pk=individual_id, gedcom_tree_id=tree_id
        )

        try:
            x = float(request.POST.get("x_percent", ""))
            y = float(request.POST.get("y_percent", ""))
            w = float(request.POST.get("width_percent", ""))
            h = float(request.POST.get("height_percent", ""))
        except (TypeError, ValueError):
            messages.error(request, _("Ungültige Auswahl. Bitte ein Rechteck auf dem Bild markieren."))
            return redirect(request.path)

        try:
            portrait = create_portrait_from_crop(media, individual, x, y, w, h)
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect(request.path)
        except OSError as exc:
            messages.error(
                request,
                _("Bild konnte nicht gelesen werden: %(detail)s") % {"detail": exc},
            )
            return redirect(request.path)

        messages.success(
            request,
            _("Portrait für %(person)s erstellt und als Profilbild gesetzt.")
            % {"person": individual.full_name()},
        )
        return redirect(
            "genview:media-detail",
            tree_id=tree_id,
            pk=portrait.pk,
        )

    def _handle_colorize(self, request, media):
        from .colorize_client import colorize_via_api
        from .utils import create_colorized_media

        if not media.is_image or not media.file or not media.file.name:
            messages.error(request, _("Nur Bilddateien können kolorisiert werden."))
            return redirect(request.path)

        result = colorize_via_api(media.file.path)
        if result["error"]:
            messages.error(
                request,
                _("Kolorisierung fehlgeschlagen: %(detail)s") % {"detail": result["error"]},
            )
            return redirect(request.path)
        if not result["image"]:
            messages.error(request, _("ColorNode lieferte kein Bild."))
            return redirect(request.path)

        try:
            colorized = create_colorized_media(media, result["image"])
        except (ValueError, OSError) as exc:
            messages.error(request, str(exc))
            return redirect(request.path)

        messages.success(
            request,
            _("Kolorisiertes Bild gespeichert. Das Original bleibt unverändert."),
        )
        return redirect(
            "genview:media-detail",
            tree_id=self.kwargs.get("tree_id"),
            pk=colorized.pk,
        )

    # -------------------------------------------------
    # Action-Handler 1: Erkennung & Prozentrechnung
    # -------------------------------------------------
    def _handle_detection(self, request, media):
        from .utils import detect_and_save_faces

        tree_id = self.kwargs.get("tree_id")
        result = detect_and_save_faces(media, tree_id)

        if result["error"]:
            messages.error(
                request,
                _("Erkennungs-Fehler: %(detail)s") % {"detail": result["error"]},
            )
            return redirect(request.path)

        if result["faces_found"] == 0:
            messages.info(
                request,
                _("Keine Gesichter im Bild erkannt. Bestehende Markierungen bleiben erhalten."),
            )
            return redirect(request.path)

        if result["suggested"] > 0:
            messages.success(
                request,
                _("%(saved)s Gesicht(er) erkannt, davon %(matched)s Vorschläge zur Prüfung.")
                % {"saved": result["faces_found"], "matched": result["suggested"]},
            )
        else:
            messages.success(
                request,
                _("%(count)s Gesicht(er) erkannt und gespeichert.")
                % {"count": result["faces_found"]},
            )

        return redirect(request.path)

    # -------------------------------------------------
    # Action-Handler 2: Zuweisung einer Person
    # -------------------------------------------------
    def _handle_assignment(self, request, media):
        tag_id = request.POST.get("tag_id")
        indiv_id = request.POST.get("individual_id")
        
        tag = get_object_or_404(FaceTag, pk=tag_id, media=media)

        if indiv_id:
            tree_id = self.kwargs.get("tree_id")
            individual = get_object_or_404(Individual, pk=indiv_id, gedcom_tree_id=tree_id)
            tag.individual = individual
            tag.suggested_individual = None
            tag.match_distance = None
            tag.save()
            messages.success(request, _("Gesicht erfolgreich mit %(person)s verknüpft.") % {"person": individual})
        else:
            messages.warning(request, _("Keine Person ausgewählt – Tag bleibt unverknüpft."))
            
        return redirect(request.path)
    

class MediaObjectListView(TreeAccessMixin, SortableListViewMixin, FilterableListViewMixin, ListView):
    model = MediaObject
    template_name = "genview/mediaobject_list.html"
    context_object_name = "media"
    paginate_by = 24

    # --- Konfiguration für SortableListViewMixin ---
    sortable_fields = MEDIA_GALLERY_SORT_FIELDS
    default_sort_field = 'title'
    default_sort_dir = 'asc'

    # --- Konfiguration für FilterableListViewMixin ---
    search_fields = ['title', 'description', 'individuals__given_name', 'individuals__surname']
    exact_filter_fields = ['category']

    def get_queryset(self):
        qs = _media_gallery_queryset(
            self.request,
            self.kwargs["tree_id"],
            self.get_apply_privacy(),
            ordering=self.get_ordering(),
        )

        # Face tags: linked vs still unassigned (Subquery avoids M2M search inflate)
        linked_faces = (
            FaceTag.objects.filter(
                media_id=OuterRef("pk"),
                individual_id__isnull=False,
            )
            .values("media_id")
            .annotate(_c=Count("id"))
            .values("_c")[:1]
        )
        unlinked_faces = (
            FaceTag.objects.filter(
                media_id=OuterRef("pk"),
                individual_id__isnull=True,
            )
            .values("media_id")
            .annotate(_c=Count("id"))
            .values("_c")[:1]
        )
        qs = qs.annotate(
            linked_face_count=Coalesce(
                Subquery(linked_faces, output_field=IntegerField()),
                Value(0),
            ),
            unlinked_face_count=Coalesce(
                Subquery(unlinked_faces, output_field=IntegerField()),
                Value(0),
            ),
        )

        return qs.prefetch_related(
            "individuals",
            "families__husband",
            "families__wife",
            "events__event_type",
            "events__individual",
            "events__family__husband",
            "events__family__wife",
            "places",
            "entity_tags",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['tree_id'] = self.kwargs['tree_id']
        
        # Damit das Dropdown im Template die echten Kategorien kennt (Foto, Dokument)
        context['category_choices'] = MediaObject.Category.choices
        context['current_filter_faces'] = self.request.GET.get('faces', '')
        context['current_filter_links'] = self.request.GET.get('links', '')
        context["gallery_navigation_query"] = _media_gallery_state(
            self.request, include_marker=True
        )
        
        return context


def _face_scan_candidate_qs(tree_id):
    """Photos that still need face detection (never scanned or have unlinked faces)."""
    return (
        MediaObject.objects.filter(
            gedcom_tree_id=tree_id,
            category=MediaObject.Category.PHOTO,
        )
        .exclude(file="")
        .exclude(file__isnull=True)
        .filter(
            Q(facetags__isnull=True) | Q(facetags__individual__isnull=True)
        )
        .distinct()
        .order_by("id")
    )


class MediaFaceScanView(FeatureRequiredMixin, LoginRequiredMixin, TreeAdminAccessMixin, TemplateView):
    """Landing page: lists pending photos and drives one-by-one AJAX progress."""

    template_name = "genview/media_face_scan.html"
    required_feature = FEATURE_FACE_RECOGNITION

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tree_id = self.kwargs["tree_id"]
        tree = get_object_or_404(Tree, pk=tree_id)
        ctx["face_recognition_consent"] = tree.face_recognition_consent
        if not tree.face_recognition_consent:
            ctx["candidate_count"] = 0
            ctx["candidates_json"] = []
            return ctx
        candidates = list(
            _face_scan_candidate_qs(tree_id).values("id", "title")
        )
        ctx["tree_id"] = tree_id
        ctx["candidate_count"] = len(candidates)
        ctx["candidates_json"] = candidates
        return ctx


class MediaFaceScanProcessView(FeatureRequiredMixin, LoginRequiredMixin, TreeAdminAccessMixin, View):
    """Process a single media object; called repeatedly by the progress UI."""

    http_method_names = ["post"]
    required_feature = FEATURE_FACE_RECOGNITION

    def post(self, request, *args, **kwargs):
        import json

        tree_id = self.kwargs["tree_id"]
        tree = get_object_or_404(Tree, pk=tree_id)
        if not tree.face_recognition_consent:
            return JsonResponse(
                {"ok": False, "error": _("Für diesen Stammbaum wurde keine Einwilligung zur Gesichtserkennung erteilt.")},
                status=403,
            )
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return JsonResponse({"ok": False, "error": "Ungültige Anfrage."}, status=400)

        media_id = payload.get("media_id")
        if not media_id:
            return JsonResponse({"ok": False, "error": "media_id fehlt."}, status=400)

        media = get_object_or_404(
            MediaObject,
            pk=media_id,
            gedcom_tree_id=tree_id,
            category=MediaObject.Category.PHOTO,
        )

        from .utils import detect_and_save_faces

        result = detect_and_save_faces(media, tree_id)
        return JsonResponse(
            {
                "ok": result["ok"],
                "error": result["error"],
                "media_id": result["media_id"],
                "title": result["title"],
                "faces_found": result["faces_found"],
                "suggested": result["suggested"],
                "linked": result["suggested"],
                "detail_url": reverse(
                    "genview:media-detail",
                    kwargs={"tree_id": tree_id, "pk": media.pk},
                ),
            }
        )


class FaceSuggestionReviewView(FeatureRequiredMixin, LoginRequiredMixin, TreeAdminAccessMixin, TemplateView):
    """Review queue for unlinked faces with optional person suggestions."""

    template_name = "genview/face_suggestion_review.html"
    paginate_by = 24
    required_feature = FEATURE_FACE_RECOGNITION

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tree_id = self.kwargs["tree_id"]
        qs = (
            FaceTag.objects.filter(
                media__gedcom_tree_id=tree_id,
                individual__isnull=True,
            )
            .select_related("media", "suggested_individual")
            .order_by("-suggested_individual_id", "id")
        )
        paginator = Paginator(qs, self.paginate_by)
        page_obj = paginator.get_page(self.request.GET.get("page"))
        ctx["face_tags"] = page_obj.object_list
        ctx["page_obj"] = page_obj
        ctx["is_paginated"] = page_obj.has_other_pages()
        return ctx

    def _redirect_back(self, request, tree_id):
        page = request.POST.get("page") or request.GET.get("page")
        url = reverse("genview:face-suggestion-review", kwargs={"tree_id": tree_id})
        if page:
            url = f"{url}?page={page}"
        return redirect(url)

    def post(self, request, *args, **kwargs):
        tree_id = self.kwargs["tree_id"]
        tag = get_object_or_404(
            FaceTag,
            pk=request.POST.get("tag_id"),
            media__gedcom_tree_id=tree_id,
            individual__isnull=True,
        )
        action = request.POST.get("action")
        if action == "accept" and tag.suggested_individual_id:
            tag.individual = tag.suggested_individual
            tag.suggested_individual = None
            tag.match_distance = None
            tag.save()
            messages.success(
                request,
                _("Vorschlag übernommen: %(person)s")
                % {"person": tag.individual.full_name()},
            )
        elif action == "reject":
            tag.suggested_individual = None
            tag.match_distance = None
            tag.save(update_fields=["suggested_individual", "match_distance", "updated_at"])
            messages.info(request, _("Vorschlag verworfen."))
        elif action == "assign":
            indiv_id = request.POST.get("individual_id")
            if indiv_id:
                individual = get_object_or_404(Individual, pk=indiv_id, gedcom_tree_id=tree_id)
                tag.individual = individual
                tag.suggested_individual = None
                tag.match_distance = None
                tag.save()
                messages.success(
                    request,
                    _("Gesicht mit %(person)s verknüpft.") % {"person": individual.full_name()},
                )
            else:
                messages.warning(request, _("Keine Person gewählt."))
        return self._redirect_back(request, tree_id)


class FaceDataPurgeView(FeatureRequiredMixin, LoginRequiredMixin, TreeAdminAccessMixin, View):
    """Delete all biometric face vectors and face tags for one tree."""

    http_method_names = ["post"]
    required_feature = FEATURE_FACE_RECOGNITION

    def post(self, request, *args, **kwargs):
        tree_id = self.kwargs["tree_id"]
        deleted, deletion_details = FaceTag.objects.filter(
            media__gedcom_tree_id=tree_id
        ).delete()
        messages.success(
            request,
            _("Biometrische Gesichtsdaten wurden entfernt (%(count)s Datensätze).")
            % {"count": deleted},
        )
        return redirect("genview:face-suggestion-review", tree_id=tree_id)


class DocumentSuggestionReviewView(FeatureRequiredMixin, LoginRequiredMixin, TreeAdminAccessMixin, TemplateView):
    """Central queue for OCR-derived event suggestions."""

    template_name = "genview/document_suggestion_review.html"
    required_feature = FEATURE_OCR

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tree_id = self.kwargs["tree_id"]
        ctx["suggestions"] = (
            DocumentExtractionSuggestion.objects.filter(
                media__gedcom_tree_id=tree_id,
                status=DocumentExtractionSuggestion.Status.PENDING,
            )
            .select_related("media", "individual", "place")
            .order_by("media_id", "-created_at")[:200]
        )
        return ctx

    def post(self, request, *args, **kwargs):
        from .document_intelligence import apply_document_suggestion

        tree_id = self.kwargs["tree_id"]
        suggestion = get_object_or_404(
            DocumentExtractionSuggestion,
            pk=request.POST.get("suggestion_id"),
            media__gedcom_tree_id=tree_id,
            status=DocumentExtractionSuggestion.Status.PENDING,
        )
        action = request.POST.get("action")
        if action == "accept":
            try:
                event = apply_document_suggestion(suggestion, tree_id)
                messages.success(
                    request,
                    _("Ereignis „%(etype)s“ erstellt.") % {"etype": event.event_type.name},
                )
            except ValueError as exc:
                messages.error(request, str(exc))
        elif action == "reject":
            suggestion.status = DocumentExtractionSuggestion.Status.REJECTED
            suggestion.save(update_fields=["status", "updated_at"])
            messages.info(request, _("Vorschlag abgelehnt."))
        return redirect("genview:document-suggestion-review", tree_id=tree_id)


class MediaObjectCreateView(LoginRequiredMixin, TreeEditAccessMixin, CreateView):
    model = MediaObject
    form_class = MediaObjectForm
    template_name = "genview/mediaobject_form.html"

    def dispatch(self, request, *args, **kwargs):
        # Deine bisherige, perfekte Logik bleibt!
        self.person = None
        self.family = None
        self.source = None
        self.event = None
        self.place = None

        tree_id = kwargs.get("tree_id")

        if "person_pk" in kwargs:
            self.person = get_object_or_404(Individual, pk=kwargs.get("person_pk"), gedcom_tree_id=tree_id)
        if "family_pk" in kwargs:
            self.family = get_object_or_404(Family, pk=kwargs.get("family_pk"), gedcom_tree_id=tree_id)
        if "source_pk" in kwargs:
            self.source = get_object_or_404(Source, pk=kwargs.get("source_pk"), gedcom_tree_id=tree_id)
        if "event_pk" in kwargs:
            self.event = get_object_or_404(Event, pk=kwargs.get("event_pk"), gedcom_tree_id=tree_id)
        if "place_pk" in kwargs:
            self.place = get_object_or_404(Place, pk=kwargs.get("place_pk"), gedcom_tree_id=tree_id)

        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        # Baum-ID an die Form übergeben (für die Querysets)
        kwargs["tree_id"] = self.kwargs.get("tree_id")
        kwargs["person"] = self.person
        kwargs["family"] = self.family
        kwargs["source"] = self.source
        kwargs["event"] = self.event
        kwargs["place"] = self.place
        return kwargs

    def get_context_data(self, **kwargs):
        """Übergibt die gefundenen Objekte an das Template, damit JS sie anzeigen kann."""
        context = super().get_context_data(**kwargs)
        context['tree_id'] = self.kwargs.get("tree_id")
        context['person'] = self.person
        context['family'] = self.family
        context['source'] = self.source
        context['event'] = self.event
        context['place'] = self.place
        return context

    def form_valid(self, form):
        # 1. Den Baum zuweisen
        form.instance.gedcom_tree_id = self.kwargs.get("tree_id")
        
        # 2. Speichern. Da wir ein ModelForm nutzen, speichert super().form_valid() 
        # das Objekt UND alle ausgewählten Many-to-Many Verbindungen aus dem Formular automatisch!
        response = super().form_valid(form)
        
        # Hinweis: Die .add() Aufrufe haben wir entfernt! 
        # Warum? Weil die Felder jetzt im UI vorbefüllt sind. Wenn der Nutzer das 
        # vorbefüllte Feld versehentlich weggklickt, würde .add() es gegen seinen Willen 
        # wieder hinzufügen. Wir vertrauen jetzt voll auf das Formular.
        return response

    def get_success_url(self):
        tree_id = self.kwargs.get("tree_id")
        messages.success(self.request, _("Bild erfolgreich hochgeladen."))

        if self.person:
            return reverse_lazy(
                "genview:individual-detail",  
                kwargs={"tree_id": tree_id, "pk": self.person.pk},
            )
        if self.family:
            return reverse_lazy(
                "genview:family-detail", 
                kwargs={"tree_id": tree_id, "pk": self.family.pk}
            )
        if self.source:
            return reverse_lazy(
                "genview:source-detail", 
                kwargs={"tree_id": tree_id, "pk": self.source.pk}
            )
        if self.event:  # <-- NEU
            return reverse_lazy(
                "genview:event-edit",  # Use the URL name for your event edit view
                kwargs={"tree_id": tree_id, "pk": self.event.pk}
            )
        if self.place:
            return reverse_lazy(
                "genview:place-detail",
                kwargs={"tree_id": tree_id, "pk": self.place.pk},
            )

        # Fallback: Zur Medien-Übersicht des Baums
        return reverse_lazy("genview:media-list", kwargs={"tree_id": tree_id})
   

class MediaObjectUpdateView(LoginRequiredMixin, TreeEditAccessMixin, UpdateView):
    model = MediaObject
    form_class = MediaObjectForm
    template_name = "genview/mediaobject_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()

        # Person übergeben (bei CreateView ggf. None, wenn man aus der Galerie kommt)
        kwargs["person"] = getattr(self, "person", None)

        # NEU: Baum-ID für die Sicherheits-Filter im Formular übergeben!
        kwargs["tree_id"] = self.kwargs.get("tree_id")

        return kwargs

    def get_queryset(self):
        # SICHERHEITS-FIX: Stelle sicher, dass das gesuchte Media-Objekt
        # auch wirklich zu dem Baum in der URL gehört!
        tree_id = self.kwargs.get("tree_id")
        return MediaObject.objects.filter(gedcom_tree_id=tree_id)

    def get_success_url(self):
        tree_id = self.kwargs.get("tree_id")

        # LOGIK: Nach dem Update einfach auf die Detail-Seite des Bildes leiten!
        tree_id = self.kwargs.get("tree_id")
        messages.success(self.request, _("Medium erfolgreich aktualisiert."))
        return reverse_lazy("genview:media-detail", kwargs={"tree_id": tree_id, "pk": self.object.pk})


class MediaObjectDeleteView(LoginRequiredMixin, TreeEditAccessMixin, DeleteView):
    model = MediaObject
    template_name = "genview/mediaobject_confirm_delete.html"

    def get_queryset(self):
        # SICHERHEITS-FIX: Verhindert, dass Bilder anderer Bäume gelöscht werden
        tree_id = self.kwargs.get("tree_id")
        return MediaObject.objects.filter(gedcom_tree_id=tree_id)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Reiche die person_pk aus der URL an das Template weiter (falls vorhanden)
        context["person_pk"] = self.kwargs.get("person_pk")
        return context

    def get_success_url(self):
        tree_id = self.kwargs.get("tree_id")
        person_pk = self.kwargs.get("person_pk")

        messages.success(self.request, _("Bild wurde entfernt."))

        if person_pk:
            return reverse_lazy(
                "genview:individual-detail",
                kwargs={"tree_id": tree_id, "pk": person_pk},
            )

        # Fallback, falls kein person_pk in der URL übergeben wurde
        return reverse_lazy("genview:tree-list")


class MediaObjectUnlinkFromIndividualView(LoginRequiredMixin, TreeEditAccessMixin, View):
    """Remove only a person's link to shared media; never delete the media."""

    template_name = "genview/mediaobject_confirm_unlink.html"

    def _objects(self):
        tree_id = self.kwargs["tree_id"]
        person = get_object_or_404(Individual, pk=self.kwargs["person_pk"], gedcom_tree_id=tree_id)
        media = get_object_or_404(
            MediaObject.objects.filter(gedcom_tree_id=tree_id, individuals=person),
            pk=self.kwargs["pk"],
        )
        return person, media

    def get(self, request, *args, **kwargs):
        person, media = self._objects()
        return render(request, self.template_name, {"person": person, "media": media, "tree_id": self.kwargs["tree_id"]})

    def post(self, request, *args, **kwargs):
        person, media = self._objects()
        media.individuals.remove(person)
        messages.success(request, _("Medium wurde von %(person)s getrennt; die Datei bleibt im Medienarchiv erhalten.") % {"person": person.full_name()})
        return redirect("genview:individual-detail", tree_id=self.kwargs["tree_id"], pk=person.pk)


class BulkMediaUploadView(LoginRequiredMixin, TreeAdminAccessMixin, TemplateView):
    template_name = "genview/bulk_media_upload.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        tree_id = self.kwargs.get("tree_id")
        
        # Zählen, wie viele Bilder aktuell noch in der Datenbank fehlen
        context['missing_media_count'] = MediaObject.objects.filter(
            gedcom_tree_id=tree_id,
            file=''
        ).count()
        return context

    def post(self, request, *args, **kwargs):
        tree_id = self.kwargs.get("tree_id")
        
        # 'media_files' ist der Name des Eingabefeldes im HTML-Formular
        files = request.FILES.getlist('media_files')
        
        matched_count = 0
        unmatched_count = 0

        for uploaded_file in files:
            try:
                validate_media_upload(uploaded_file)
            except ValidationError:
                unmatched_count += 1
                continue

            # Exact basename match only (avoid photo.jpg matching old_photo.jpg).
            from pathlib import PurePath
            basename = PurePath(uploaded_file.name).name
            media_objs = MediaObject.objects.filter(
                gedcom_tree_id=tree_id,
                file="",
            ).filter(
                Q(gedcom_original_filepath__iexact=basename)
                | Q(gedcom_original_filepath__iendswith="/" + basename)
                | Q(gedcom_original_filepath__iendswith="\\" + basename)
            )

            if media_objs.count() == 1:
                media = media_objs.first()
                media.file = uploaded_file
                media.save()
                matched_count += 1
            else:
                unmatched_count += 1

        # Nutzer-Feedback
        if matched_count > 0:
            messages.success(request, _("%(count)s Bilder wurden erfolgreich zugeordnet!") % {"count": matched_count})
        if unmatched_count > 0:
            messages.warning(request, _("%(count)s hochgeladene Dateien konnten keinem fehlenden Eintrag zugeordnet werden.") % {"count": unmatched_count})

        # Nach dem Post-Request laden wir die Seite neu (Post/Redirect/Get-Pattern)
        return redirect('genview:bulk-media-upload', tree_id=tree_id)


class ToggleMediaCategoryView(LoginRequiredMixin, TreeEditAccessMixin, View):
    """
    Schaltet die Kategorie eines MediaObject von PHOTO ↔ DOCUMENT.
    Erwartet JSON-Body: {"id": <media_id>}
    Liefert JSON-Response: {"id": ..., "new_category": "...", "error": null}
    """
    def post(self, request, *args, **kwargs):
        try:
            data = request.POST or request.body
            # JSON-Payload akzeptieren
            if request.content_type == "application/json":
                import json
                payload = json.loads(request.body)
            else:
                payload = request.POST
            media_id = payload.get("id")
            if not media_id:
                return HttpResponseBadRequest(
                    JsonResponse({"error": "Keine ID übergeben"}))
        except Exception as e:
            return HttpResponseBadRequest(JsonResponse({"error": str(e)}))

        tree_id = self.kwargs.get("tree_id")
        media = get_object_or_404(MediaObject, pk=media_id, gedcom_tree_id=tree_id)

        # ---- Kategorie umschalten ----
        if media.category == MediaObject.Category.PHOTO:
            media.category = MediaObject.Category.DOCUMENT
        else:
            media.category = MediaObject.Category.PHOTO
        media.save(update_fields=["category"])

        return JsonResponse({
            "id": media.id,
            "new_category": media.category,
            "error": None,
        })


# --------------------------------------------------------------
# 6️⃣ Places
# --------------------------------------------------------------

# --- 1. List View ---
class PlaceListView(TreeAccessMixin, SortableListViewMixin, FilterableListViewMixin, ListView):
    model = Place
    template_name = "genview/place_list.html"
    context_object_name = "places"
    paginate_by = 50

    # --- Sorting---
    sortable_fields = ['name', 'event_count']
    default_sort_field = 'name'
    default_sort_dir = 'asc'

    # --- Filter ---
    search_fields = [
        'name',
        'gov_id',
    ]

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        # Fetch places for this tree, count the linked events, and sort alphabetically
        qs = Place.objects.filter(gedcom_tree_id=tree_id).annotate(
            event_count=Count('events')).prefetch_related("entity_tags")
        
        # 2. Filter aus dem Mixin anwenden (durchsucht die search_fields)
        filters = self.get_queryset_filters()
        if filters:
            qs = qs.filter(filters)

        ordering = self.get_ordering()
        if ordering in ("event_count", "-event_count"):
            qs = qs.order_by(ordering, "name", "pk")
        elif ordering:
            qs = qs.order_by(ordering, "pk")

        return qs
    

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Pass the tree_id so we can build links in the template
        context["tree_id"] = self.kwargs.get("tree_id")
        return context

# --- 2. Detail View ---
class PlaceDetailView(TreeAccessMixin, DetailView):
    model = Place
    template_name = "genview/place_detail.html"
    context_object_name = "place"

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        apply_privacy = self.get_apply_privacy()

        sorted_events_qs = apply_privacy_to_event_qs(
            Event.objects.select_related(
                "event_type",
                "individual",
                "family__husband",
                "family__wife",
            ).prefetch_related("entity_tags").order_by(F("parsed_date").asc(nulls_last=True)),
            apply_privacy,
            tree_id,
        )

        return Place.objects.filter(gedcom_tree_id=tree_id).prefetch_related(
            "entity_tags",
            "media_objects",
            Prefetch("events", queryset=sorted_events_qs)
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        events = list(self.object.events.all())
        ctx["place_events"] = events
        ctx["place_event_count"] = len(events)
        ctx["place_media"] = _visible_media_qs(
            self.object.media_objects.all(),
            self.get_apply_privacy(),
            self.kwargs.get("tree_id"),
        )
        story_mentions_for_context(ctx, self.object)
        return ctx

# --- 3. Create View ---
class PlaceCreateView(LoginRequiredMixin, TreeEditAccessMixin, CreateView):
    model = Place
    form_class = PlaceForm
    template_name = "genview/place_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tree_id"] = self.kwargs.get("tree_id")
        return kwargs

    def form_valid(self, form):
        form.instance.gedcom_tree_id = self.kwargs.get("tree_id")
        form.instance.gov_id = normalize_gov_id(form.cleaned_data.get("gov_id"))
        messages.success(self.request, _("Ort erfolgreich hinzugefügt."))
        response = super().form_valid(form)
        _sync_place_gov_if_changed(self.request, form.instance, previous_gov_id="")
        return response

    def get_success_url(self):
        return reverse_lazy(
            "genview:place-detail",
            kwargs={"tree_id": self.kwargs.get("tree_id"), "pk": self.object.pk},
        )
    
# --- 4. Update View ---
class PlaceUpdateView(LoginRequiredMixin, TreeEditAccessMixin, UpdateView):
    model = Place
    form_class = PlaceForm
    template_name = "genview/place_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tree_id"] = self.kwargs.get("tree_id")
        return kwargs

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        return Place.objects.filter(gedcom_tree_id=tree_id)

    def form_valid(self, form):
        previous_gov_id = ""
        if form.instance.pk:
            previous_gov_id = (
                Place.objects.filter(pk=form.instance.pk).values_list("gov_id", flat=True).first()
                or ""
            )
        form.instance.gov_id = normalize_gov_id(form.cleaned_data.get("gov_id"))
        response = super().form_valid(form)
        _sync_place_gov_if_changed(self.request, form.instance, previous_gov_id=previous_gov_id)
        return response

    def get_success_url(self):
        tree_id = self.kwargs.get("tree_id")
        messages.success(self.request, _("Orte aktualisiert."))
        return reverse_lazy("genview:place-list", kwargs={"tree_id": tree_id})

# --- 5. Delete View ---
class PlaceDeleteView(LoginRequiredMixin, TreeEditAccessMixin, DeleteView):
    model = Place
    template_name = "genview/place_confirm_delete.html"

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        return Place.objects.filter(gedcom_tree_id=tree_id)
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["tree_id"] = self.kwargs.get("tree_id")
        return context

    def get_success_url(self):
        tree_id = self.kwargs.get("tree_id")
        messages.success(self.request, _("Der Ort wurde erfolgreich gelöscht."))
        return reverse_lazy("genview:place-list", kwargs={"tree_id": tree_id})
    

class PlaceDeduplicationView(LoginRequiredMixin, TreeAdminAccessMixin, TemplateView):
    template_name = "genview/place_deduplication.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tree_id = self.kwargs.get("tree_id")
        
        # Wir übergeben jetzt die Cluster an das Template
        ctx['clusters'] = get_similar_place_clusters(tree_id, threshold=0.80)
        return ctx

    def post(self, request, *args, **kwargs):
        tree_id = self.kwargs.get("tree_id")
        
        # Der eine Ort, den der Nutzer per Radio-Button gewählt hat
        master_id = request.POST.get("master_id")
        
        # getlist() ist wichtig in Django, um alle versteckten inputs mit demselben Namen als Liste zu holen!
        cluster_ids = request.POST.getlist("cluster_ids")
        
        if master_id and cluster_ids:
            # 1. Master-Ort laden
            master_place = get_object_or_404(Place, pk=master_id, gedcom_tree_id=tree_id)
            
            # 2. Die Duplikate filtern (Alle Cluster-IDs, AUSSER dem gewählten Master)
            duplicate_ids = [cid for cid in cluster_ids if str(cid) != str(master_id)]
            
            if duplicate_ids:
                # 3. Alle Duplikat-Objekte auf einmal aus der DB laden
                duplicate_places = Place.objects.filter(pk__in=duplicate_ids, gedcom_tree_id=tree_id)
                duplicates_count = duplicate_places.count()
                
                # 4. Den dynamischen Merge ausführen
                merge_multiple_places(master_place, duplicate_places)
                
                messages.success(
                    request, 
                    _("Erfolgreich! %(count)s Ort(e) wurden gelöscht und in '%(name)s' integriert.") % {"count": duplicates_count, "name": master_place.name}
                )
            else:
                messages.info(request, _("Es gab keine Duplikate zum Zusammenführen."))
            
        return redirect(request.path)


class PlaceGeocodeView(LoginRequiredMixin, TreeEditAccessMixin, View):
    """
    Erwartet POST-Parameter `place_id`.  Holt den Ort, fragt Nominatim,
    speichert die ersten Koordinaten und gibt das Ergebnis als JSON zurück
    (für AJAX) oder leitet zurück zu `PlaceDetailView` (falls kein AJAX).
    """
    def post(self, request, *args, **kwargs):
        place_id = request.POST.get("place_id")
        # Prefer URL tree_id; ignore spoofed POST tree_id when they disagree.
        tree_id = self.kwargs.get("tree_id") or request.POST.get("tree_id")

        if not tree_id:
            return HttpResponseBadRequest("Missing tree_id")

        if not place_id:
            return HttpResponseBadRequest("Missing place_id")

        place = get_object_or_404(Place, pk=place_id, gedcom_tree_id=tree_id)

        # Build die Such-Query.  Priorität: address > name
        query = place.name
        if not query:
            messages.error(request, _("Ort hat weder Namen noch Adresse – kein Geocode möglich."))
            return redirect(reverse('genview:place-detail', args=[tree_id, place.pk]))

        try:
            results = geocode_place(query, limit=1, country_codes="de")
        except Exception as exc:
            messages.error(request, _("Nominatim-Fehler: %(detail)s") % {"detail": exc})
            return redirect(reverse('genview:place-detail', args=[tree_id, place.pk]))

        if not results:
            messages.warning(request, _("Keine Koordinaten für „%(query)s“ gefunden.") % {"query": query})
            return redirect(reverse('genview:place-detail', args=[tree_id, place.pk]))

        best = results[0]
        place.latitude = best["lat"]
        place.longitude = best["lon"]
        place.save()

        logger.info(best)

        # Wenn es ein AJAX-Request ist, return JSON
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({
                "status": "ok",
                "lat": place.latitude,
                "lon": place.longitude,
                "display_name": best["display_name"],
                "message": _("Koordinaten für %(query)s wurden gefunden.") % {"query": query}
            })
        # Sonst: normales Redirect + Django-Message
        messages.success(request,
                         _("Koordinaten (%(lat)s, %(lon)s) für „%(query)s“ gespeichert.") % {"lat": place.latitude, "lon": place.longitude, "query": query})
        return redirect(reverse('genview:place-detail', args=[tree_id, place.pk]))


def _place_gov_json_error(exc, *, status=502):
    return JsonResponse({"status": "error", "error": str(exc)}, status=status)


def _sync_place_gov_if_changed(request, place, *, previous_gov_id=""):
    new_id = normalize_gov_id(place.gov_id)
    if new_id == (previous_gov_id or ""):
        return
    if not new_id:
        place.gov_data = None
        place.gov_synced_at = None
        place.save(update_fields=["gov_data", "gov_synced_at", "updated_at"])
        return
    try:
        place.sync_from_gov()
        messages.success(
            request,
            _("GOV-Daten für „%(id)s“ wurden geladen.") % {"id": place.gov_id},
        )
    except GovError as exc:
        messages.warning(
            request,
            _("GOV-Kennung gespeichert, Daten konnten nicht geladen werden: %(detail)s")
            % {"detail": exc},
        )


class PlaceGovSearchView(LoginRequiredMixin, TreeEditAccessMixin, View):
    """AJAX search against the GOV gazetteer."""

    def get(self, request, *args, **kwargs):
        query = (request.GET.get("q") or "").strip()
        if len(query) < 2:
            return JsonResponse({"status": "ok", "results": []})
        try:
            results = search_places(query)
        except GovError as exc:
            return _place_gov_json_error(exc)
        return JsonResponse({"status": "ok", "results": results})


class PlaceGovLinkView(LoginRequiredMixin, TreeEditAccessMixin, View):
    """Link a Place to a GOV object and cache the payload."""

    def post(self, request, *args, **kwargs):
        tree_id = self.kwargs.get("tree_id")
        place = get_object_or_404(Place, pk=kwargs["pk"], gedcom_tree_id=tree_id)
        gov_id = normalize_gov_id(request.POST.get("gov_id"))
        if not gov_id:
            return HttpResponseBadRequest("Missing gov_id")

        fill_coords = request.POST.get("fill_coords") != "0"
        try:
            payload = fetch_object(gov_id)
        except GovError as exc:
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return _place_gov_json_error(exc)
            messages.error(request, _("GOV-Fehler: %(detail)s") % {"detail": exc})
            return redirect(reverse("genview:place-detail", args=[tree_id, place.pk]))

        place.apply_gov_payload(payload, fill_coords=fill_coords)
        place.save()

        message = _("Ort mit GOV „%(id)s“ verknüpft.") % {"id": place.gov_id}
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse(
                {
                    "status": "ok",
                    "gov_id": place.gov_id,
                    "url": place.gov_item_url,
                    "current_name": place.name_at(),
                    "lat": str(place.latitude) if place.latitude is not None else None,
                    "lon": str(place.longitude) if place.longitude is not None else None,
                    "history": [
                        {
                            "value": entry["value"],
                            "lang": entry["lang"],
                            "lang_label": entry["lang_label"],
                            "valid_from": entry["valid_from"].isoformat() if entry["valid_from"] else None,
                            "valid_to": entry["valid_to"].isoformat() if entry["valid_to"] else None,
                        }
                        for entry in place.gov_name_history()
                    ],
                    "message": message,
                }
            )
        messages.success(request, message)
        return redirect(reverse("genview:place-detail", args=[tree_id, place.pk]))


class PlaceGovUnlinkView(LoginRequiredMixin, TreeEditAccessMixin, View):
    def post(self, request, *args, **kwargs):
        tree_id = self.kwargs.get("tree_id")
        place = get_object_or_404(Place, pk=kwargs["pk"], gedcom_tree_id=tree_id)
        place.clear_gov()
        message = _("GOV-Verknüpfung entfernt.")
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"status": "ok", "message": message})
        messages.success(request, message)
        return redirect(reverse("genview:place-detail", args=[tree_id, place.pk]))


class PlaceGovRefreshView(LoginRequiredMixin, TreeEditAccessMixin, View):
    def post(self, request, *args, **kwargs):
        tree_id = self.kwargs.get("tree_id")
        place = get_object_or_404(Place, pk=kwargs["pk"], gedcom_tree_id=tree_id)
        if not place.gov_id:
            return HttpResponseBadRequest("Missing gov_id")
        try:
            place.sync_from_gov(fill_coords=False)
        except GovError as exc:
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return _place_gov_json_error(exc)
            messages.error(request, _("GOV-Fehler: %(detail)s") % {"detail": exc})
            return redirect(reverse("genview:place-detail", args=[tree_id, place.pk]))

        message = _("GOV-Daten wurden aktualisiert.")
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse(
                {
                    "status": "ok",
                    "gov_id": place.gov_id,
                    "current_name": place.name_at(),
                    "message": message,
                }
            )
        messages.success(request, message)
        return redirect(reverse("genview:place-detail", args=[tree_id, place.pk]))


# --------------------------------------------------------------
# 7️⃣ Events
# --------------------------------------------------------------

# --- 1. List View ---
class EventListView(TreeAccessMixin, SortableListViewMixin, FilterableListViewMixin, ListView):
    model = Event
    template_name = "genview/event_list.html"
    context_object_name = "events"
    paginate_by = 50

    # --- Sorting---
    sortable_fields = ['person_sort', 'parsed_date', 'place']
    default_sort_field = 'parsed_date'
    default_sort_dir = 'asc'

    # --- Filter ---
    search_fields = [
        'individual__given_name', 'individual__surname',
        'family__husband__given_name', 'family__husband__surname',
        'family__wife__given_name', 'family__wife__surname'
    ]
    # Filtert jetzt automatisch auf die ID des EventTypes im ForeignKey
    exact_filter_fields = ['event_type']  

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        
        # FIX 1: 'event_type' zu select_related hinzugefügt für optimale Performance!
        qs = Event.objects.filter(gedcom_tree_id=tree_id).select_related(
            'individual', 'family__husband', 'family__wife', 'event_type'
        ).prefetch_related("entity_tags").annotate(
            person_sort=Coalesce(
                'individual__surname',
                'family__husband__surname',
                'family__wife__surname'
            )
        )

        filters = self.get_queryset_filters()
        if filters:
            qs = qs.filter(filters)

        ordering = self.get_ordering()
        if ordering:
            if ordering.startswith('-'):
                field_name = ordering[1:]
                qs = qs.order_by(F(field_name).desc(nulls_last=True))
            else:
                qs = qs.order_by(F(ordering).asc(nulls_last=True))

        return apply_privacy_to_event_qs(qs, self.get_apply_privacy(), tree_id)
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        
        # FIX 2: Wir holen die dynamischen Event-Typen aus der neuen Tabelle
        # (Alphabetisch sortiert, damit das Dropdown schön aufgeräumt ist)
        context['event_types'] = EventType.objects.all().order_by('name') 
        
        return context


class EventDetailView(TreeAccessMixin, DetailView):
    model = Event
    template_name = "genview/event_detail.html"

    def get_queryset(self):
        """
        Sicherheit: Stellt sicher, dass das Event überhaupt zu dem Baum 
        gehört, der in der URL aufgerufen wurde.
        Performance: Lädt die verknüpften Tabellen direkt mit.
        """
        tree_id = self.kwargs.get("tree_id")
        return Event.objects.filter(gedcom_tree_id=tree_id).select_related(
            'event_type', 'individual', 'family', 'place'
        ).prefetch_related("entity_tags")

    # -----------------------------------------------------------------
    # Security Check for Data Privacy
    # -----------------------------------------------------------------
    def get_object(self, queryset=None):
        # 1. Hole das EREIGNIS aus der Datenbank.
        # (Das get_queryset oben sichert bereits ab, dass es zum Baum gehört)
        event = super().get_object(queryset)

        # 2. Nutze die Helfermethode aus dem TreeAccessMixin
        apply_privacy = self.get_apply_privacy()

        # 3. Die IDOR-Sperre: Wenn Datenschutz gilt UND das Ereignis vertraulich ist:
        if apply_privacy and event.is_confidential:
            raise PermissionDenied(
                "Dieses Ereignis unterliegt den Datenschutzrichtlinien. "
                "Sie haben keine Berechtigung, diese Detailseite aufzurufen."
            )

        # 4. Nur wenn alles okay ist, wird das Ereignis an das Template übergeben
        return event


def _event_return_family_id(request, event=None):
    family_id = request.GET.get("family") or request.GET.get("next_family")
    if family_id:
        return family_id
    if event is not None and getattr(event, "family_id", None):
        return str(event.family_id)
    return None


def _event_success_url(request, tree_id, event):
    family_id = _event_return_family_id(request, event)
    if family_id and Family.objects.filter(
        pk=family_id, gedcom_tree_id=tree_id
    ).exists():
        return reverse(
            "genview:family-detail",
            kwargs={"tree_id": tree_id, "pk": family_id},
        )
    if event.individual_id:
        return reverse(
            "genview:individual-detail",
            kwargs={"tree_id": tree_id, "pk": event.individual_id},
        )
    if event.family_id:
        return reverse(
            "genview:family-detail",
            kwargs={"tree_id": tree_id, "pk": event.family_id},
        )
    return reverse("genview:event-list", kwargs={"tree_id": tree_id})


def _person_is_child_of_family(person_id, family_id, tree_id) -> bool:
    return ChildFamilyLink.objects.filter(
        child_id=person_id,
        family_id=family_id,
        family__gedcom_tree_id=tree_id,
    ).exists()


def _editor_may_mutate_event(event, tree_id) -> bool:
    if event.family_id:
        return True
    if not event.individual_id:
        return False
    if getattr(event.event_type, "tag", None) != "BIRT":
        return False
    return ChildFamilyLink.objects.filter(
        child_id=event.individual_id,
        family__gedcom_tree_id=tree_id,
    ).exists()
    

class EventCreateView(LoginRequiredMixin, TreeAdminAccessMixin, CreateView):
    model = Event
    form_class = EventForm
    template_name = "genview/event_form.html"

    def test_func(self):
        tree_id = self.kwargs.get("tree_id")
        if user_can_admin_tree(self.request.user, tree_id):
            return True
        if not user_can_edit_tree(self.request.user, tree_id):
            return False
        if self.get_target_type() == "family":
            return True
        return self._is_family_child_birth_context()

    def get_target_type(self):
        if self.kwargs.get("target_type"):
            return self.kwargs["target_type"]
        if self.kwargs.get("person_pk") or self.request.GET.get("individual"):
            return "individual"
        if self.kwargs.get("family_pk") or self.request.GET.get("family"):
            return "family"
        return "individual"

    def _is_family_child_birth_context(self):
        person = self._resolve_person()
        family = self._resolve_family()
        tree_id = self.kwargs.get("tree_id")
        if not person or not family:
            return False
        return _person_is_child_of_family(person.pk, family.pk, tree_id)

    def _resolve_person(self):
        tree_id = self.kwargs.get("tree_id")
        person_id = self.kwargs.get("person_pk") or self.request.GET.get("individual")
        if not person_id:
            return None
        return get_object_or_404(Individual, pk=person_id, gedcom_tree_id=tree_id)

    def _resolve_family(self):
        tree_id = self.kwargs.get("tree_id")
        family_id = self.kwargs.get("family_pk") or self.request.GET.get("family")
        if not family_id:
            return None
        return get_object_or_404(Family, pk=family_id, gedcom_tree_id=tree_id)

    def get_initial(self):
        initial = super().get_initial()
        person = self._resolve_person()
        family = self._resolve_family()
        if person:
            initial["individual"] = person.pk
        if family:
            initial["family"] = family.pk
        return initial

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["target_type"] = self.get_target_type()
        kwargs["tree_id"] = self.kwargs.get("tree_id")
        kwargs["birth_only"] = self._is_family_child_birth_context()
        return kwargs

    def form_valid(self, form):
        # 1. Den Baum zuweisen
        form.instance.gedcom_tree_id = self.kwargs.get("tree_id")
        
        # 2. Speichern lassen (dadurch wird self.object erstellt)
        response = super().form_valid(form)
        
        # 3. Maßgeschneiderte Erfolgsmeldung NACH dem erfolgreichen Speichern
        if self.object.individual:
            messages.success(self.request, _("Ereignis für %(person)s erfolgreich hinzugefügt.") % {"person": self.object.individual})
        elif self.object.family:
            messages.success(self.request, _("Familien-Ereignis erfolgreich hinzugefügt."))
        else:
            messages.success(self.request, _("Ereignis erfolgreich gespeichert."))

        return response

    def get_success_url(self):
        return _event_success_url(
            self.request, self.kwargs.get("tree_id"), self.object
        )
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["target_type"] = self.get_target_type()
        context["tree_id"] = self.kwargs.get("tree_id")
        context["person"] = self._resolve_person()
        context["family"] = self._resolve_family()
        return context


class EventUpdateView(LoginRequiredMixin, TreeAdminAccessMixin, UpdateView):
    model = Event
    form_class = EventForm
    template_name = "genview/event_form.html"

    def test_func(self):
        tree_id = self.kwargs.get("tree_id")
        if user_can_admin_tree(self.request.user, tree_id):
            return True
        if not user_can_edit_tree(self.request.user, tree_id):
            return False
        event = (
            Event.objects.filter(pk=self.kwargs.get("pk"), gedcom_tree_id=tree_id)
            .select_related("event_type")
            .first()
        )
        return bool(event and _editor_may_mutate_event(event, tree_id))

    def get_queryset(self):
        # SECURITY FIX: Verhindert das Bearbeiten von fremden Events per geratener ID
        tree_id = self.kwargs.get("tree_id")
        return Event.objects.filter(gedcom_tree_id=tree_id)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tree_id"] = self.kwargs.get("tree_id")
        
        # FIX: Dem Formular mitteilen, welchen Typ wir gerade bearbeiten,
        # damit es irrelevante Dropdowns (wie Familie bei einer Person) versteckt.
        if self.object.family:
            kwargs["target_type"] = "family"
        else:
            kwargs["target_type"] = "individual"
            
        return kwargs

    def form_valid(self, form):
        # FIX: Saubere Erfolgsmeldungen (und kein "Bild" mehr 😉)
        if self.object.individual:
            messages.success(self.request, _("Ereignis für %(person)s erfolgreich aktualisiert.") % {"person": self.object.individual})
        elif self.object.family:
            messages.success(self.request, _("Familien-Ereignis erfolgreich aktualisiert."))
        else:
            messages.success(self.request, _("Ereignis erfolgreich aktualisiert."))

        return super().form_valid(form)
    
    def get_success_url(self):
        return _event_success_url(
            self.request, self.kwargs.get("tree_id"), self.object
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["tree_id"] = self.kwargs.get("tree_id")
        
        # Den target_type auch an das Template übergeben (nützlich für Überschriften)
        context["target_type"] = "family" if self.object.family else "individual"
        context["person"] = self.object.individual
        context["family"] = self.object.family
        return context


class AddExistingMediaToEventView(LoginRequiredMixin, TreeAdminAccessMixin, FormView):
    template_name = "genview/add_existing_media.html"
    form_class = AddExistingMediaForm

    def get_form_kwargs(self):
        """Übergibt den aktuellen Stammbaum an die Form für das Queryset."""
        kwargs = super().get_form_kwargs()
        # TreeAccessMixin stellt meistens das Tree-Objekt bereit, 
        # alternativ holen wir es über die URL-Parameter
        tree_id = self.kwargs.get("tree_id")
        kwargs['tree'] = get_object_or_404(Tree, pk=tree_id)
        kwargs['target_obj'] = get_object_or_404(Event, pk=self.kwargs["event_id"], gedcom_tree_id=tree_id)
        return kwargs

    def form_valid(self, form):
        tree_id = self.kwargs.get("tree_id")
        event_id = self.kwargs.get("event_id")
        
        # Das bestehende Ereignis holen
        event = get_object_or_404(Event, pk=event_id, gedcom_tree_id=tree_id)
        
        # Die ausgewählten Medien aus der Form holen
        selected_media = form.cleaned_data['media_objects']
        
        # MAGIE: Mittels .add(*queryset) fügen wir alle ausgewählten Medien 
        # dem Many-to-Many Feld 'media_objects' des Events hinzu!
        event.media_objects.add(*selected_media)
        
        messages.success(self.request, _("%(count)s Medien erfolgreich mit dem Ereignis verknüpft.") % {"count": selected_media.count()})
        
        # Weiterleitung zurück zur Detailseite des Events oder der Person
        if event.individual:
            return redirect('genview:individual-detail', tree_id=tree_id, pk=event.individual.pk)
        elif event.family:
            return redirect('genview:family-detail', tree_id=tree_id, pk=event.family.pk)
        return redirect('genview:tree-dashboard', tree_id=tree_id)


class EventDeleteView(LoginRequiredMixin, TreeAdminAccessMixin, DeleteView):
    model = Event
    template_name = "genview/event_confirm_delete.html"

    def test_func(self):
        tree_id = self.kwargs.get("tree_id")
        if user_can_admin_tree(self.request.user, tree_id):
            return True
        if not user_can_edit_tree(self.request.user, tree_id):
            return False
        event = (
            Event.objects.filter(pk=self.kwargs.get("pk"), gedcom_tree_id=tree_id)
            .select_related("event_type")
            .first()
        )
        return bool(event and _editor_may_mutate_event(event, tree_id))

    def get_queryset(self):
        return Event.objects.filter(gedcom_tree_id=self.kwargs.get("tree_id"))

    def get_success_url(self):
        tree_id = self.kwargs.get("tree_id")
        if self.object.family_id:
            messages.success(self.request, _("Familien-Ereignis erfolgreich gelöscht."))
        else:
            messages.success(self.request, _("Ereignis erfolgreich gelöscht."))
        return _event_success_url(self.request, tree_id, self.object)

   
#
# 7️⃣.1️⃣ EventTypes
# --------------------------------------------------------------


# 1. READ: Liste aller EventTypes
class EventTypeListView(SuperuserRequiredMixin, ListView):
    model = EventType
    template_name = "genview/eventtype_list.html"
    context_object_name = "event_types"

# 2. CREATE: Neuen EventType anlegen
class EventTypeCreateView(SuperuserRequiredMixin, CreateView):
    model = EventType
    fields = ['tag', 'name', 'category', 'is_visible']
    template_name = "genview/eventtype_form.html"
    success_url = reverse_lazy('genview:eventtype-list')

# 3. UPDATE: Bestehenden EventType bearbeiten
class EventTypeUpdateView(SuperuserRequiredMixin, UpdateView):
    model = EventType
    fields = ['tag', 'name', 'category', 'is_visible']
    template_name = "genview/eventtype_form.html"
    success_url = reverse_lazy('genview:eventtype-list')

# 4. DELETE: EventType löschen (Vorsicht wegen on_delete=RESTRICT)
class EventTypeDeleteView(SuperuserRequiredMixin, DeleteView):
    model = EventType
    template_name = "genview/eventtype_confirm_delete.html"
    success_url = reverse_lazy('genview:eventtype-list')


ENTITY_TAG_TARGETS = {
    "individual": Individual,
    "family": Family,
    "event": Event,
    "place": Place,
    "media": MediaObject,
}


class EntityTagBrowseView(LoginRequiredMixin, TreeAccessMixin, TemplateView):
    """Authenticated overview of records that carry the selected tags."""

    template_name = "genview/entitytag_browse.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tree_id = self.kwargs.get("tree_id")
        apply_privacy = self.get_apply_privacy()
        all_tags = list(
            EntityTag.objects.filter(gedcom_tree_id=tree_id).order_by("name")
        )
        valid_ids = {tag.pk for tag in all_tags}
        selected_ids = []
        for raw in self.request.GET.getlist("tag"):
            try:
                tag_id = int(raw)
            except (TypeError, ValueError):
                continue
            if tag_id in valid_ids and tag_id not in selected_ids:
                selected_ids.append(tag_id)

        ctx["all_tags"] = all_tags
        ctx["selected_tag_ids"] = set(selected_ids)
        ctx["selected_tags"] = [tag for tag in all_tags if tag.pk in selected_ids]
        ctx["individuals"] = []
        ctx["families"] = []
        ctx["events"] = []
        ctx["places"] = []
        ctx["media_items"] = []
        ctx["result_count"] = 0
        if not selected_ids:
            return ctx

        tag_filter = Q(entity_tags__in=selected_ids)
        individuals = list(
            apply_privacy_to_individual_qs(
                Individual.objects.filter(gedcom_tree_id=tree_id)
                .filter(tag_filter)
                .distinct()
                .prefetch_related("entity_tags")
                .order_by("surname", "given_name"),
                apply_privacy,
            )
        )
        families = list(
            apply_privacy_to_family_qs(
                Family.objects.filter(gedcom_tree_id=tree_id)
                .filter(tag_filter)
                .select_related("husband", "wife")
                .distinct()
                .prefetch_related("entity_tags")
                .order_by("gedcom_id"),
                apply_privacy,
                tree_id,
            )
        )
        events = list(
            apply_privacy_to_event_qs(
                Event.objects.filter(gedcom_tree_id=tree_id)
                .filter(tag_filter)
                .select_related(
                    "event_type",
                    "individual",
                    "family__husband",
                    "family__wife",
                )
                .distinct()
                .prefetch_related("entity_tags")
                .order_by(F("parsed_date").asc(nulls_last=True), "pk"),
                apply_privacy,
                tree_id,
            )
        )
        places = list(
            Place.objects.filter(gedcom_tree_id=tree_id)
            .filter(tag_filter)
            .distinct()
            .prefetch_related("entity_tags")
            .order_by("name")
        )
        media_items = list(
            apply_privacy_to_media_qs(
                MediaObject.objects.filter(gedcom_tree_id=tree_id)
                .filter(tag_filter)
                .distinct()
                .prefetch_related("entity_tags")
                .order_by("title"),
                apply_privacy,
                tree_id,
            )
        )
        ctx["individuals"] = individuals
        ctx["families"] = families
        ctx["events"] = events
        ctx["places"] = places
        ctx["media_items"] = media_items
        ctx["result_count"] = (
            len(individuals)
            + len(families)
            + len(events)
            + len(places)
            + len(media_items)
        )
        return ctx


class EntityTagListView(LoginRequiredMixin, TreeAccessMixin, ListView):
    model = EntityTag
    template_name = "genview/entitytag_list.html"
    context_object_name = "entity_tags"

    def get_queryset(self):
        return EntityTag.objects.filter(
            gedcom_tree_id=self.kwargs.get("tree_id")
        ).order_by("name")


class EntityTagCreateView(LoginRequiredMixin, TreeEditAccessMixin, CreateView):
    model = EntityTag
    form_class = EntityTagForm
    template_name = "genview/entitytag_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tree_id"] = self.kwargs.get("tree_id")
        return kwargs

    def form_valid(self, form):
        form.instance.gedcom_tree_id = self.kwargs.get("tree_id")
        messages.success(self.request, _("Markierung angelegt."))
        return super().form_valid(form)

    def get_success_url(self):
        return reverse(
            "genview:entity-tag-list",
            kwargs={"tree_id": self.kwargs.get("tree_id")},
        )


class EntityTagUpdateView(LoginRequiredMixin, TreeEditAccessMixin, UpdateView):
    model = EntityTag
    form_class = EntityTagForm
    template_name = "genview/entitytag_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tree_id"] = self.kwargs.get("tree_id")
        return kwargs

    def get_queryset(self):
        return EntityTag.objects.filter(gedcom_tree_id=self.kwargs.get("tree_id"))

    def form_valid(self, form):
        messages.success(self.request, _("Markierung gespeichert."))
        return super().form_valid(form)

    def get_success_url(self):
        return reverse(
            "genview:entity-tag-list",
            kwargs={"tree_id": self.kwargs.get("tree_id")},
        )


class EntityTagDeleteView(LoginRequiredMixin, TreeEditAccessMixin, DeleteView):
    model = EntityTag
    template_name = "genview/entitytag_confirm_delete.html"

    def get_queryset(self):
        return EntityTag.objects.filter(gedcom_tree_id=self.kwargs.get("tree_id"))

    def get_success_url(self):
        messages.success(self.request, _("Markierung gelöscht."))
        return reverse(
            "genview:entity-tag-list",
            kwargs={"tree_id": self.kwargs.get("tree_id")},
        )


class EntityTagAssignView(LoginRequiredMixin, TreeEditAccessMixin, View):
    http_method_names = ["post"]

    def post(self, request, tree_id, target, pk):
        model = ENTITY_TAG_TARGETS.get(target)
        if model is None:
            raise Http404()
        obj = get_object_or_404(model, pk=pk, gedcom_tree_id=tree_id)
        tag_ids = request.POST.getlist("tag_ids")
        tags = EntityTag.objects.filter(gedcom_tree_id=tree_id, pk__in=tag_ids)
        obj.entity_tags.set(tags)
        messages.success(request, _("Markierungen aktualisiert."))
        next_url = request.POST.get("next") or ""
        if not next_url.startswith("/") or next_url.startswith("//"):
            next_url = obj.get_absolute_url()
        return redirect(next_url)


# --------------------------------------------------------------
# 2️⃣ Sources
# --------------------------------------------------------------

# --- 1. List View ---
class SourceListView(TreeAccessMixin, ListView):
    model = Source
    template_name = "genview/source_list.html"
    context_object_name = "sources"
    paginate_by = 25

    def get_queryset(self):
        # SECURITY FIX: Only show sources for this tree
        tree_id = self.kwargs.get("tree_id")
        return apply_privacy_to_source_qs(
            Source.objects.filter(gedcom_tree_id=tree_id),
            self.get_apply_privacy(),
            tree_id,
        ).order_by("title")

# --- 2. Detail View ---
class SourceDetailView(TreeAccessMixin, DetailView):
    model = Source
    template_name = "genview/source_detail.html"
    context_object_name = "source"

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        apply_privacy = self.get_apply_privacy()
        events_qs = apply_privacy_to_event_qs(
            Event.objects.select_related(
                "event_type",
                "individual",
                "family__husband",
                "family__wife",
            ),
            apply_privacy,
            tree_id,
        )
        return apply_privacy_to_source_qs(
            Source.objects.filter(gedcom_tree_id=tree_id), apply_privacy, tree_id
        ).prefetch_related(
            Prefetch("events", queryset=events_qs)
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["source_events"] = list(self.object.events.all())
        return ctx

# --- 3. Create View ---
class SourceCreateView(LoginRequiredMixin, TreeEditAccessMixin, CreateView):
    model = Source
    form_class = SourceForm
    template_name = "genview/source_form.html"

    def form_valid(self, form):
        # Automatically assign the source to the current tree
        tree_id = self.kwargs.get("tree_id")
        form.instance.gedcom_tree_id = tree_id
        messages.success(self.request, _("Quelle erfolgreich erstellt."))
        return super().form_valid(form)

    def get_success_url(self):
        tree_id = self.kwargs.get("tree_id")
        return reverse_lazy("genview:source-list", kwargs={"tree_id": tree_id})

# --- 4. Update View ---
class SourceUpdateView(LoginRequiredMixin, TreeEditAccessMixin, UpdateView):
    model = Source
    form_class = SourceForm
    template_name = "genview/source_form.html"

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        return Source.objects.filter(gedcom_tree_id=tree_id)

    def get_success_url(self):
        tree_id = self.kwargs.get("tree_id")
        messages.success(self.request, _("Quelle aktualisiert."))
        return reverse_lazy("genview:source-list", kwargs={"tree_id": tree_id})

class AddExistingMediaToSourceView(LoginRequiredMixin, TreeEditAccessMixin, FormView):
    template_name = "genview/add_existing_media.html"
    form_class = AddExistingMediaForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        tree_id = self.kwargs.get("tree_id")
        kwargs['tree'] = get_object_or_404(Tree, pk=tree_id)
        kwargs['target_obj'] = get_object_or_404(Source, pk=self.kwargs["source_id"], gedcom_tree_id=tree_id)
        return kwargs

    def form_valid(self, form):
        tree_id = self.kwargs.get("tree_id")
        source_id = self.kwargs.get("source_id")
        
        # Die bestehende Quelle holen
        source = get_object_or_404(Source, pk=source_id, gedcom_tree_id=tree_id)
        
        # Die ausgewählten Medien holen
        selected_media = form.cleaned_data['media_objects']
        
        # Da 'sources' im MediaObject definiert ist, greifen wir über den 
        # related_name 'media_objects' von der Quelle aus darauf zu:
        source.media_objects.add(*selected_media)
        
        messages.success(self.request, _("%(count)s Medien erfolgreich mit der Quelle verknüpft.") % {"count": selected_media.count()})
        
        # Zurück zur Detailseite der Quelle leiten
        return redirect('genview:source-detail', tree_id=tree_id, pk=source.pk)


class AddExistingMediaToPlaceView(LoginRequiredMixin, TreeEditAccessMixin, FormView):
    template_name = "genview/add_existing_media.html"
    form_class = AddExistingMediaForm

    def dispatch(self, request, *args, **kwargs):
        tree_id = self.kwargs.get("tree_id")
        self.place = get_object_or_404(
            Place, pk=self.kwargs.get("place_id"), gedcom_tree_id=tree_id
        )
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        tree_id = self.kwargs.get("tree_id")
        kwargs["tree"] = get_object_or_404(Tree, pk=tree_id)
        kwargs["target_obj"] = self.place
        return kwargs

    def form_valid(self, form):
        selected_media = form.cleaned_data["media_objects"]
        self.place.media_objects.add(*selected_media)
        messages.success(
            self.request,
            _("%(count)s Medien erfolgreich mit dem Ort verknüpft.")
            % {"count": selected_media.count()},
        )
        return redirect(
            "genview:place-detail",
            tree_id=self.kwargs.get("tree_id"),
            pk=self.place.pk,
        )


# --- 5. Delete View ---
class SourceDeleteView(LoginRequiredMixin, TreeEditAccessMixin, DeleteView):
    model = Source
    template_name = "genview/source_confirm_delete.html"

    def get_queryset(self):
        tree_id = self.kwargs.get("tree_id")
        return Source.objects.filter(gedcom_tree_id=tree_id)

    def get_success_url(self):
        tree_id = self.kwargs.get("tree_id")
        messages.success(self.request, _("Quelle gelöscht."))
        return reverse_lazy("genview:source-list", kwargs={"tree_id": tree_id})
    

# --------------------------------------------------------------
# Search API
# --------------------------------------------------------------

class GenericSelect2APIView(TreeAccessMixin, View):
    """
    Eine generische API-View für Select2-Dropdowns.
    Kann für jedes beliebige Modell im Stammbaum verwendet werden.
    """
    model = None          # Z.B. Individual, Source, Place
    search_fields = []    # Z.B. ['given_name', 'surname'] oder ['title']
    extra_term_q = None   # Optional callable(term) -> Q
    
    def get_display_text(self, obj):
        """
        Kann überschrieben werden, um festzulegen, wie das Objekt 
        im Dropdown angezeigt wird. Standard: Die __str__ Methode.
        """
        return str(obj)

    def get(self, request, *args, **kwargs):
        tree_id = self.kwargs.get("tree_id")
        query = request.GET.get('q', '').strip()
        
        if len(query) < 2:
            return JsonResponse({'results': []})
            
        # 1. Auf den aktuellen Stammbaum filtern
        qs = self.model.objects.filter(gedcom_tree_id=tree_id)
        apply_privacy = self.get_apply_privacy()
        if self.model is Individual:
            qs = apply_privacy_to_individual_qs(qs, apply_privacy)
        elif self.model is Family:
            qs = apply_privacy_to_family_qs(qs, apply_privacy, tree_id)
        elif self.model is MediaObject:
            qs = apply_privacy_to_media_qs(qs, apply_privacy, tree_id)
        elif self.model is Event:
            qs = apply_privacy_to_event_qs(qs, apply_privacy, tree_id)
        elif self.model is Source:
            qs = apply_privacy_to_source_qs(qs, apply_privacy, tree_id)

        # 2. Token search: AND matches first, then OR (e.g. "Max Werner" → Werner Max)
        extra_term_q = getattr(self, "extra_term_q", None)
        if self.search_fields or extra_term_q:
            objects = _search_queryset_by_tokens(
                qs, query, self.search_fields, limit=30, extra_term_q=extra_term_q
            )
        else:
            objects = []
        
        # 4. JSON zusammenbauen
        results = [
            {'id': obj.id, 'text': self.get_display_text(obj)} 
            for obj in objects
        ]
        
        return JsonResponse({'results': results})
    
# --- Die API für Personen ---
class IndividualSearchAPIView(GenericSelect2APIView):
    model = Individual
    search_fields = [
        "given_name",
        "surname",
        "gedcom_id",
        "alternative_names__given_name",
        "alternative_names__surname",
    ]
    extra_term_q = staticmethod(Individual.title_search_q)

    def get_display_text(self, obj):
        return f"{obj.civil_name()} ({obj.gedcom_id})"

# --- Die API für Quellen ---
class SourceSearchAPIView(GenericSelect2APIView):
    model = Source
    search_fields = ['title', 'author', 'gedcom_id']

    def get_display_text(self, obj):
        return f"{obj.title} ({obj.gedcom_id})" if obj.gedcom_id else obj.title


class _QuickCreateAPIView(LoginRequiredMixin, TreeEditAccessMixin, View):
    """JSON POST helper for creating records from Select2 modals."""

    http_method_names = ["post"]

    def handle_no_permission(self):
        tree = getattr(self, "gedcom_tree", None)
        if tree is None:
            tree = Tree.objects.filter(pk=self.kwargs.get("tree_id")).first()
        if not user_may_see_tree(self.request.user, tree):
            raise Http404()
        if self.request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse(
                {"error": _("Keine Berechtigung, diesen Datensatz anzulegen.")},
                status=403,
            )
        return super().handle_no_permission()


class SourceQuickCreateAPIView(_QuickCreateAPIView):
    def post(self, request, *args, **kwargs):
        tree_id = self.kwargs.get("tree_id")
        form = SourceQuickCreateForm(request.POST)
        if not form.is_valid():
            return JsonResponse({"errors": form.errors}, status=400)

        source = form.save(commit=False)
        source.gedcom_tree_id = tree_id
        source.save()
        text = f"{source.title} ({source.gedcom_id})" if source.gedcom_id else source.title
        return JsonResponse({"id": source.pk, "text": text})


class PlaceQuickCreateAPIView(_QuickCreateAPIView):
    def post(self, request, *args, **kwargs):
        tree_id = self.kwargs.get("tree_id")
        name = (request.POST.get("name") or "").strip()
        if name:
            existing = Place.objects.filter(gedcom_tree_id=tree_id, name=name).first()
            if existing:
                return JsonResponse(
                    {"id": existing.pk, "text": existing.name, "existing": True}
                )

        post = request.POST.copy()
        if name:
            post["name"] = name
        form = PlaceForm(post)
        if not form.is_valid():
            return JsonResponse({"errors": form.errors}, status=400)

        place = form.save(commit=False)
        place.gedcom_tree_id = tree_id
        try:
            with transaction.atomic():
                place.save()
        except IntegrityError:
            existing = Place.objects.filter(gedcom_tree_id=tree_id, name=place.name).first()
            if existing:
                return JsonResponse(
                    {"id": existing.pk, "text": existing.name, "existing": True}
                )
            raise
        return JsonResponse({"id": place.pk, "text": place.name})

# --- Die API für Familien ---
class FamilySearchAPIView(GenericSelect2APIView):
    model = Family
    search_fields = ['gedcom_id', 'husband__surname', 'wife__surname']
    
    def get_display_text(self, obj):
        # Nutzt einfach die __str__ Methode deiner Familie (z.B. "Mustermann & Müller")
        return f"{obj} ({obj.gedcom_id})"
    
# --- Die API für Events ---    
class EventSearchAPIView(GenericSelect2APIView):
    model = Event
    # Wir suchen im Event-Typ, im Datum, in der Notiz/Description und im Namen der Person!
    search_fields = [
        'event_type__name', 
        'raw_date', 
        'description',
        'individual__given_name',
        'individual__surname',
        'family__husband__surname'
    ]
    
    def get_display_text(self, obj):
        """
        Baut einen sprechenden Namen für das Dropdown zusammen.
        Beispiel: 'Geburt - 1880 (Max Mustermann)' oder 'Heirat - 1890 (Familie Müller)'
        """
        # 1. Typ und Datum
        event_name = obj.event_type.name if obj.event_type else "Unbekanntes Ereignis"
        date_str = obj.parsed_date.strftime('%d.%m.%Y') if obj.parsed_date else obj.raw_date
        date_display = f" am {date_str}" if date_str else ""
        
        # 2. Wem gehört das Event?
        owner_display = ""
        if obj.individual:
            owner_display = f" ({obj.individual.given_name} {obj.individual.surname})"
        elif obj.family:
            owner_display = f" (Familie {obj.family})"
            
        return f"{event_name}{date_display}{owner_display}"    

# --- Die API für Media Objects --- 
class MediaSearchAPIView(GenericSelect2APIView):
    model = MediaObject
    # Wir suchen im Titel, in der Beschreibung und im Dateipfad!
    search_fields = ['title', 'description', 'gedcom_original_filepath']
    
    def get_display_text(self, obj):
        # Zeigt z.B. "Hochzeitsfoto (Foto)" oder "Geburtsurkunde Max (Dokument)" an
        category = obj.get_category_display()
        title = obj.title if obj.title else "Ohne Titel"
        return f"{title} [{category}]"

# --- Die API für Orte ---     
class PlaceSearchAPIView(GenericSelect2APIView):
    model = Place
    search_fields = ['name', 'gov_id']
    
    def get_display_text(self, obj):
        return obj.name


class UserSearchAPIView(LoginRequiredMixin, View):
    """
    AJAX endpoint for Select2 user search (membership management).
    Restricted to tree admins / superusers; returns minimal fields.
    """
    def get(self, request, *args, **kwargs):
        if not request.user.is_superuser:
            is_tree_admin = TreeMembership.objects.filter(
                user=request.user,
                role=TreeMembership.Role.ADMIN,
            ).exists()
            if not is_tree_admin:
                raise PermissionDenied("Nur Stammbaum-Admins dürfen Benutzer suchen.")

        query = request.GET.get('q', '').strip()
        if len(query) < 2:
            return JsonResponse({'results': []})

        users_qs = User.objects.exclude(is_superuser=True)
        user_fields = ["username", "first_name", "last_name"]
        users = _search_queryset_by_tokens(users_qs, query, user_fields, limit=20)

        results = []
        for u in users:
            full = u.get_full_name().strip()
            display = f"{u.username} ({full})" if full else u.username
            results.append({'id': u.id, 'text': display})

        return JsonResponse({'results': results})

# --------------------------------------------------------------
# --- ADMIN
# --------------------------------------------------------------

from io import StringIO
import tempfile
from django.core.management import call_command
from .forms import GedcomImportForm, TreeMembershipForm, UserRegisterForm


class RegisterView(CreateView):
    form_class = UserRegisterForm
    template_name = 'genview/register.html'
    success_url = reverse_lazy('two_factor:login') # Nach Erfolg zurück zum Login
    RATE_LIMIT = 5
    RATE_WINDOW_SECONDS = 3600

    def dispatch(self, request, *args, **kwargs):
        # Wenn ein bereits eingeloggter User versucht sich zu registrieren,
        # leiten wir ihn einfach auf das Dashboard weiter.
        if request.user.is_authenticated:
            return redirect('genview:tree-list') # Passe das an deine Startseite an
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        from django.core.cache import cache

        ip = self.request.META.get("REMOTE_ADDR", "unknown")
        key = f"register_rate:{ip}"
        count = cache.get(key, 0)
        if count >= self.RATE_LIMIT:
            messages.error(
                self.request,
                _("Zu viele Registrierungsversuche. Bitte später erneut versuchen."),
            )
            return redirect(self.success_url)
        cache.set(key, count + 1, self.RATE_WINDOW_SECONDS)

        # Formular validieren, aber noch nicht final in die DB schreiben
        user = form.save(commit=False)
        
        # 🔥 DER SICHERHEITS-SCHLÜSSEL: 
        # Account ist inaktiv, bis der Superadmin ihn freischaltet!
        user.is_active = False 
        user.save()

        # Dem User eine freundliche Nachricht anzeigen
        messages.info(
            self.request, 
            _("Registrierung für „%(username)s“ erfolgreich! Dein Account ist aktuell noch inaktiv. Ein Administrator prüft deine Anmeldung und schaltet dich in Kürze frei.") % {"username": user.username}
        )
        return redirect(self.success_url)


# --- 1. Die Listenansicht aller Benutzer ---
class UserManagementListView(SuperuserRequiredMixin, ListView):
    model = User
    template_name = "genview/user_management.html"
    context_object_name = "users"

    def get_queryset(self):
        # Wir listen alle User auf, außer den Superuser selbst (damit man sich nicht aus Versehen löscht)
        return User.objects.exclude(is_superuser=True).order_by('-date_joined')


# --- 2. Die Action-View für Aktivierung und Löschen ---
class UserManagementActionView(SuperuserRequiredMixin, View):
    def post(self, request, user_id, action):
        user = get_object_or_404(User, pk=user_id)
        
        if action == "toggle_active":
            user.is_active = not user.is_active
            user.save()
            status = "aktiviert" if user.is_active else "deaktiviert"
            messages.success(request, _("Benutzer %(username)s wurde erfolgreich %(status)s.") % {"username": user.username, "status": status})
            
        elif action == "delete":
            username = user.username
            user.delete()
            messages.success(request, _("Benutzer %(username)s wurde dauerhaft gelöscht.") % {"username": username})
            
        return redirect('genview:user-management-list')


class AppSettingsView(SuperuserRequiredMixin, UpdateView):
    """Site-wide feature switches (OCR, face recognition, tree query)."""

    form_class = AppSettingsForm
    template_name = "genview/app_settings.html"
    success_url = reverse_lazy("genview:app-settings")

    def get_object(self, queryset=None):
        from core.features import get_app_settings

        return get_app_settings()

    def form_valid(self, form):
        messages.success(self.request, _("Einstellungen gespeichert."))
        return super().form_valid(form)


class GedcomImportView(SuperuserRequiredMixin, FormView):
    """
    Front-End-Ersatz für `python manage.py import_gedcom`.
    1. User wählt Datei + Namen → POST
    2. Wir speichern die Datei kurzzeitig in einem TemporaryFile
    3. `call_command('import_gedcom', <temp-path>, '--tree-name', <name>)`
    4. Bei Erfolg: Success-Message + Weiterleitung zur Baum-Detail-Seite
    5. Bei Fehler: Fehlermeldung im Formular anzeigen
    """
    template_name = "genview/gedcom_import.html"
    form_class = GedcomImportForm
    success_url = reverse_lazy("tree-list")   # ggf. an deine Ansicht anpassen

    # -----------------------------------------------------------------
    # Optional: Wenn du das Edit-Mixin nicht nutzt, überschreibe `test_func`
    # -----------------------------------------------------------------
    # def test_func(self):
    #     # Beispiel: jeder eingeloggte User darf importieren
    #     return self.request.user.is_authenticated

    def form_valid(self, form):
        gedcom_file = form.cleaned_data["gedcom_file"]
        tree_name   = form.cleaned_data["tree_name"]

        out_stream = StringIO()
        err_stream = StringIO()

        # 1️⃣ Temporäre Datei erzeugen (wird automatisch gelöscht)
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            for chunk in gedcom_file.chunks():
                tmp.write(chunk)
            tmp_path = tmp.name

        # 2️⃣ Management-Command ausführen
        try:
            # Das gleiche CLI-Interface wie im Terminal:
            call_command(
                "import_gedcom",
                tmp_path,
                "--tree-name",
                tree_name,
                stdout=out_stream, # Fängt self.stdout.write() ab
                stderr=err_stream, # Fängt self.stderr.write() ab
            )

            # 🔥 HIER IST DER TRICK: Die Texte aus dem Puffer extrahieren!
            import_log = out_stream.getvalue()
            error_log = err_stream.getvalue()
            
            # (Optional für dich als Entwickler: Den Text trotzdem ins Server-Terminal drucken)
            print("--- GEDCOM IMPORT PROTOKOLL ---")
            print(import_log)
            if error_log:
                print("--- FEHLER ---")
                print(error_log)

            # 🔥 NEU: Den gerade erstellten Baum holen und die ADMIN-Rolle vergeben 🔥
            # (order_by('-id') garantiert, dass wir den allerneuesten Baum erwischen, 
            # falls jemand zufällig exakt denselben Namen nochmal verwendet)
            new_tree = Tree.objects.filter(name=tree_name).order_by('-id').first()
            
            if new_tree:
                TreeMembership.objects.get_or_create(
                    user=self.request.user,
                    gedcom_tree=new_tree,
                    defaults={'role': TreeMembership.Role.ADMIN}
                )

        except Exception as exc:                 # catch any DB-/Import-Fehler
            messages.error(self.request,
                _("Import fehlgeschlagen: %(detail)s") % {"detail": exc})
            return self.form_invalid(form)
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

        # 4️⃣ Erfolgsmeldung (temp file already removed in finally)
        messages.success(self.request,
            _("GEDCOM-Datei erfolgreich importiert – Stammbaum „%(name)s“ angelegt.") % {"name": tree_name})
        return super().form_valid(form)

    # -----------------------------------------------------------------
    # Hilfs-Methoden, um das Command-Output ggf. zu loggen
    # -----------------------------------------------------------------
    def _capture_stdout(self):
        from io import StringIO
        self._stdout_buf = StringIO()
        return self._stdout_buf

    def _capture_stderr(self):
        from io import StringIO
        self._stderr_buf = StringIO()
        return self._stderr_buf


class TreeMembershipManageView(LoginRequiredMixin, TreeAdminAccessMixin, View):
    template_name = "genview/tree_membership_manage.html"

    def get_formset(self, tree, post_data=None):
        """Erstellt das Formset für die bestehenden Mitglieder dieses Baums."""
        MembershipFormSet = modelformset_factory(
            TreeMembership,
            form=TreeMembershipForm,
            extra=0,
            can_delete=True # Aktiviert Djangos interne Löschlogik im Formset
        )
        queryset = TreeMembership.objects.filter(gedcom_tree=tree).select_related('user')
        return MembershipFormSet(data=post_data, queryset=queryset)

    def get(self, request, tree_id):
        tree = get_object_or_404(Tree, pk=tree_id)
        formset = self.get_formset(tree)
        return render(request, self.template_name, {
            'tree': tree,
            'formset': formset,
            'tree_id': tree_id,
        })

    def post(self, request, tree_id):
        tree = get_object_or_404(Tree, pk=tree_id)

        # 🔥 NEU: Prüfen, ob der Sichtbarkeits-Schalter geklickt wurde
        if 'toggle_public' in request.POST:
            tree.is_public = not tree.is_public
            tree.save(update_fields=["is_public"])
            status = "öffentlich zugänglich" if tree.is_public else "privat und geschützt"
            messages.info(request, _("Der Stammbaum ist jetzt %(status)s.") % {"status": status})
            return redirect('genview:manage-memberships', tree_id=tree.id)

        if 'toggle_show_living' in request.POST:
            tree.show_living_people = not tree.show_living_people
            tree.save(update_fields=["show_living_people"])
            status = (
                "lebende Personen für Gäste sichtbar"
                if tree.show_living_people
                else "lebende Personen für Gäste ausgeblendet"
            )
            messages.info(
                request,
                _("Datenschutz: %(status)s.") % {"status": status},
            )
            return redirect('genview:manage-memberships', tree_id=tree.id)

        if 'toggle_face_recognition_consent' in request.POST:
            tree.face_recognition_consent = not tree.face_recognition_consent
            tree.save(update_fields=["face_recognition_consent"])
            status = (
                _("erteilt")
                if tree.face_recognition_consent
                else _("widerrufen; vorhandene Gesichtsdaten bleiben bis zur Löschung erhalten")
            )
            messages.info(request, _("Einwilligung zur Gesichtserkennung: %(status)s.") % {"status": status})
            return redirect('genview:manage-memberships', tree_id=tree.id)
        

        formset = self.get_formset(tree, request.POST)
        
        # 1. Workflow: NEUEN USER HINZUFÜGEN
        new_user_id = request.POST.get('new_user')
        new_user_role = request.POST.get('new_user_role')
        
        if new_user_id and new_user_role:
            valid_roles = {c.value for c in TreeMembership.Role}
            if new_user_role not in valid_roles:
                messages.error(request, _("Ungültige Rolle."))
                return redirect('genview:manage-memberships', tree_id=tree.id)

            new_user = get_object_or_404(User, pk=new_user_id)
            # unique_together absichern mit get_or_create
            membership, created = TreeMembership.objects.get_or_create(
                gedcom_tree=tree,
                user=new_user,
                defaults={'role': new_user_role}
            )
            if created:
                messages.success(request, _("Benutzer %(username)s wurde erfolgreich hinzugefügt.") % {"username": new_user.username})
            else:
                messages.warning(request, _("%(username)s ist bereits Mitglied in diesem Stammbaum.") % {"username": new_user.username})
            return redirect('genview:manage-memberships', tree_id=tree.id)

        # 2. Workflow: BESTEHENDE ROLLER ÄNDERN / LÖSCHEN
        if formset.is_valid():
            formset.save()
            messages.success(request, _("Mitgliederlisten und Rollen erfolgreich aktualisiert."))
            return redirect('genview:manage-memberships', tree_id=tree.id)
            
        return render(request, self.template_name, {
            'tree': tree,
            'formset': formset,
        })
    
from django.views.decorators.http import require_POST
from .decorators import superuser_required

@superuser_required(raise_exception=False, redirect_to="/no-permission/")
@require_POST
def toggle_eventtype_visibility(request, pk):
    """Schaltet die Sichtbarkeit eines EventTypes per AJAX um."""
    event_type = get_object_or_404(EventType, pk=pk)
    
    # Status umkehren
    event_type.is_visible = not event_type.is_visible
    
    # Aus Performance-Gründen nur dieses eine Feld speichern
    event_type.save(update_fields=['is_visible'])
    
    return JsonResponse({
        'status': 'success', 
        'is_visible': event_type.is_visible
    })

