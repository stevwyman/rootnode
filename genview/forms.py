# genview/forms.py
from django import forms
from django.forms import ModelForm, DateInput
from django.contrib.auth.models import User
from django.utils.translation import gettext_lazy as _
from .gedcom_text import format_gedcom_date
from .models import Individual, Family, ChildFamilyLink, Event, EventType, EntityTag, MediaObject, Source, Place, TreeMembership
from core.models import AppSettings


ALLOWED_MEDIA_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".pdf"}
MAX_MEDIA_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
MAX_IMAGE_EDGE = 10_000
MAX_PDF_PAGES = 1_000


def validate_media_upload(uploaded_file):
    """Validate an uploaded image/PDF and leave its stream ready to save."""
    if not uploaded_file:
        return uploaded_file

    name = getattr(uploaded_file, "name", "") or ""
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    if ext not in ALLOWED_MEDIA_EXTENSIONS:
        raise forms.ValidationError(
            _("Nur Bilder (JPG, PNG, GIF, WEBP) oder PDF sind erlaubt.")
        )
    if getattr(uploaded_file, "size", 0) > MAX_MEDIA_UPLOAD_BYTES:
        raise forms.ValidationError(_("Datei ist zu groß (max. 20 MiB)."))

    initial_position = uploaded_file.tell() if hasattr(uploaded_file, "tell") else None
    try:
        if ext == ".pdf":
            import fitz

            document = fitz.open(stream=uploaded_file.read(), filetype="pdf")
            try:
                if not document.is_pdf or document.page_count > MAX_PDF_PAGES:
                    raise forms.ValidationError(_("PDF ist ungültig oder zu umfangreich."))
            finally:
                document.close()
        else:
            from PIL import Image

            # Verify the encoded content first, then reopen it for dimensions.
            with Image.open(uploaded_file) as image:
                image.verify()
            if hasattr(uploaded_file, "seek"):
                uploaded_file.seek(initial_position or 0)
            with Image.open(uploaded_file) as image:
                width, height = image.size
            if width > MAX_IMAGE_EDGE or height > MAX_IMAGE_EDGE:
                raise forms.ValidationError(
                    _("Bildabmessungen sind zu groß (max. %(max)s px Kantenlänge).")
                    % {"max": MAX_IMAGE_EDGE}
                )
            if width * height > MAX_IMAGE_PIXELS:
                raise forms.ValidationError(_("Bild hat zu viele Pixel."))
    except forms.ValidationError:
        raise
    except Exception:
        label = _("PDF") if ext == ".pdf" else _("Bild")
        raise forms.ValidationError(_("Datei ist kein gültiges %(label)s.") % {"label": label})
    finally:
        if initial_position is not None and hasattr(uploaded_file, "seek"):
            uploaded_file.seek(initial_position)
    return uploaded_file


def synced_raw_date(parsed, raw, initial_parsed=None):
    """Keep the GEDCOM raw string aligned when the parsed date changes."""
    raw = (raw or "").strip()
    if parsed is None:
        return raw
    if initial_parsed is not None and parsed != initial_parsed:
        return format_gedcom_date(parsed)
    if not raw:
        return format_gedcom_date(parsed)
    return raw


def _parsed_date_widget(raw_field_id: str) -> DateInput:
    return DateInput(
        format="%Y-%m-%d",
        attrs={
            "class": "form-control js-sync-raw-date",
            "type": "date",
            "data-raw-target": raw_field_id,
        },
    )


def _bind_ajax_place_field(form, field_name, tree_id, current_place=None):
    """Limit HTML options to the current value; Select2 loads the rest via search."""
    if field_name not in form.fields:
        return
    field = form.fields[field_name]
    if tree_id:
        field.queryset = Place.objects.filter(gedcom_tree_id=tree_id)
    else:
        field.queryset = Place.objects.none()
    selected = []
    if current_place:
        selected.append(current_place)
    if form.is_bound:
        posted = (form.data.get(field_name) or "").strip()
        if posted:
            extra = field.queryset.filter(pk=posted).first()
            if extra and extra not in selected:
                selected.append(extra)
    empty_label = field.empty_label or "---------"
    field.widget.choices = [("", empty_label)] + [
        (obj.id, obj.name) for obj in selected
    ]


def bind_entity_tag_field(form, tree_id):
    if "entity_tags" not in form.fields:
        return
    qs = EntityTag.objects.none()
    if tree_id:
        qs = EntityTag.objects.filter(gedcom_tree_id=tree_id).order_by("name")
    form.fields["entity_tags"].queryset = qs
    form.fields["entity_tags"].required = False
    form.fields["entity_tags"].widget = forms.CheckboxSelectMultiple(
        attrs={"class": "entity-tag-choices"}
    )


# ----------------------------------------------------------------------
#  IndividualForm – für Person-Datensatz


# ----------------------------------------------------------------------
#  IndividualForm – für Person-Datensatz
# ----------------------------------------------------------------------
class IndividualForm(ModelForm):
    """
    Formular für das Bearbeiten einer Person inkl. Geburts-/Sterbedatum.
    Die Felder `birth_date` und `death_date` sind *virtuell* – sie werden im
    `save()`-Methoden-Override auf die zugehörigen Event-Objekte geschrieben.
    """

    # --------------------------------------------------------------
    # Virtuelle Felder
    # --------------------------------------------------------------
    birth_date_raw = forms.CharField(
        required=False,
        label=_("Geburts-Datum (Roh-String, z. B. 'ABT 1900')"),
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "z. B. 12 JAN 1885"}
        ),
    )
    birth_date_parsed = forms.DateField(
        required=False,
        label=_("Geburts-Datum (geparst)"),
        widget=_parsed_date_widget("id_birth_date_raw"),
    )
    birth_place = forms.ModelChoiceField(
        queryset=Place.objects.none(),
        required=False,
        label=_("Geburtsort"),
        widget=forms.Select(attrs={"class": "form-control select2-place select2-birth-place"}),
    )
    death_date_raw = forms.CharField(
        required=False,
        label=_("Sterbe-Datum (Roh-String)"),
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "z. B. 5 MAY 1972"}
        ),
    )
    death_date_parsed = forms.DateField(
        required=False,
        label=_("Sterbe-Datum (geparst)"),
        widget=_parsed_date_widget("id_death_date_raw"),
    )
    death_place = forms.ModelChoiceField(
        queryset=Place.objects.none(),
        required=False,
        label=_("Sterbeort"),
        widget=forms.Select(attrs={"class": "form-control select2-place select2-death-place"}),
    )

    class Meta:
        model = Individual
        fields = [
            "gedcom_id",
            "given_name",
            "name_prefix",
            "name_suffix",
            "surname",
            "sex",
            "notes",
            "sources",
            "entity_tags",
        ]
        widgets = {
            "gedcom_id": forms.TextInput(attrs={"class": "form-control"}),
            "given_name": forms.TextInput(attrs={"class": "form-control"}),
            "surname": forms.TextInput(attrs={"class": "form-control"}),
            "name_prefix": forms.TextInput(attrs={"class": "form-control"}),
            "name_suffix": forms.TextInput(attrs={"class": "form-control"}),
            "sex": forms.Select(attrs={"class": "form-select"}),
            "notes": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "sources": forms.SelectMultiple(attrs={'class': 'form-control select2-sources'}),
        }

    # --------------------------------------------------------------
    # Initial-Daten für die virtuellen Felder befüllen
    # --------------------------------------------------------------
    def __init__(self, *args, tree_id=None, **kwargs):
        super().__init__(*args, **kwargs)

        current_tree_id = tree_id
        if not current_tree_id and self.instance and self.instance.pk:
            current_tree_id = self.instance.gedcom_tree_id
        if current_tree_id and "sources" in self.fields:
            self.fields["sources"].queryset = Source.objects.filter(gedcom_tree_id=current_tree_id)
        elif "sources" in self.fields:
            self.fields["sources"].queryset = Source.objects.none()
        bind_entity_tag_field(self, current_tree_id)

        # 1. Ist es eine komplett neue Person? 
        # (Bei existierenden Personen zum Bearbeiten ist der primary key (pk) bereits gesetzt)
        is_new_person = self.instance.pk is None
        
        # 2. Welches Geschlecht steht im Startwert?
        forced_sex = self.initial.get('sex')

        # Smart Workflow: Nur sperren, wenn es eine NEUE Person ist 
        # UND das Geschlecht explizit auf Männlich ('M') oder Weiblich ('F') forciert wurde.
        if is_new_person and forced_sex in ['M', 'F']:
            self.fields['sex'].disabled = True
            self.fields['sex'].help_text = "Das Geschlecht wurde durch die gewählte Rolle automatisch festgelegt."

        # Wenn ein bereits existierendes Individual bearbeitet wird,
        # laden wir die zugehörigen BIRT-/DEAT-Events (falls vorhanden).
        birth_evt = self.instance.birth_event if self.instance.pk else None
        death_evt = self.instance.death_event if self.instance.pk else None
        if birth_evt:
            self.fields["birth_date_raw"].initial = birth_evt.raw_date
            self.fields["birth_date_parsed"].initial = birth_evt.parsed_date
            self.fields["birth_place"].initial = birth_evt.place
        if death_evt:
            self.fields["death_date_raw"].initial = death_evt.raw_date
            self.fields["death_date_parsed"].initial = death_evt.parsed_date
            self.fields["death_place"].initial = death_evt.place
        _bind_ajax_place_field(
            self,
            "birth_place",
            current_tree_id,
            birth_evt.place if birth_evt else None,
        )
        _bind_ajax_place_field(
            self,
            "death_place",
            current_tree_id,
            death_evt.place if death_evt else None,
        )

    def clean(self):
        cleaned = super().clean()
        birth_initial = self.fields["birth_date_parsed"].initial
        death_initial = self.fields["death_date_parsed"].initial
        cleaned["birth_date_raw"] = synced_raw_date(
            cleaned.get("birth_date_parsed"),
            cleaned.get("birth_date_raw"),
            birth_initial,
        )
        cleaned["death_date_raw"] = synced_raw_date(
            cleaned.get("death_date_parsed"),
            cleaned.get("death_date_raw"),
            death_initial,
        )
        return cleaned

    # --------------------------------------------------------------
    # Hilfsmethode: Event holen (oder neu anlegen)
    # --------------------------------------------------------------
    @staticmethod
    def _get_or_create_event(person: Individual, tag: str) -> Event:
        """
        Liefert das vorhandene Event mit GEDCOM-Tag ``tag`` (BIRT/DEAT)
        oder legt ein neues an, wenn keins existiert.
        """
        event = person.events.filter(event_type__tag=tag).first()
        if not event:
            event_type, _ = EventType.objects.get_or_create(
                tag=tag,
                defaults={
                    "name": "Birth" if tag == "BIRT" else "Death",
                    "category": EventType.Category.INDIVIDUAL,
                },
            )
            event = Event.objects.create(
                individual=person,
                event_type=event_type,
                gedcom_tree=person.gedcom_tree,
            )
        return event

    # --------------------------------------------------------------
    # Überschreiben von save() – schreibt die virtuellen Felder in die
    # zugehörigen Event-Instanzen.
    # --------------------------------------------------------------
    def save(self, commit=True):
        # 1️⃣ zuerst das Individual selbst speichern
        individual = super().save(commit=False)

        if commit:
            individual.save()
            self.save_m2m()  # speichert ManyToMany-Beziehungen (Sources)

        # 2️⃣ jetzt die Events für Geburt und Tod updaten
        #    (nur wenn mindestens ein Feld ausgefüllt ist)
        # ----------------------------------------------------------
        #   BIRTH
        # ----------------------------------------------------------
        birth_raw = self.cleaned_data.get("birth_date_raw")
        birth_parsed = self.cleaned_data.get("birth_date_parsed")
        birth_place = self.cleaned_data.get("birth_place")
        if birth_raw or birth_parsed or birth_place:
            birth_evt = self._get_or_create_event(individual, "BIRT")
            birth_evt.raw_date = birth_raw or ""
            birth_evt.parsed_date = birth_parsed
            birth_evt.place = birth_place
            birth_evt.save()
        else:
            # wenn beide Felder leer sind, löschen wir ggf. das Event
            Event.objects.filter(
                individual=individual,
                event_type__tag="BIRT",
            ).delete()

        # ----------------------------------------------------------
        #   DEATH
        # ----------------------------------------------------------
        death_raw = self.cleaned_data.get("death_date_raw")
        death_parsed = self.cleaned_data.get("death_date_parsed")
        death_place = self.cleaned_data.get("death_place")
        if death_raw or death_parsed or death_place:
            death_evt = self._get_or_create_event(individual, "DEAT")
            death_evt.raw_date = death_raw or ""
            death_evt.parsed_date = death_parsed
            death_evt.place = death_place
            death_evt.save()
        else:
            Event.objects.filter(
                individual=individual,
                event_type__tag="DEAT",
            ).delete()

        return individual


class IndividualSearchForm(forms.Form):
    """
    Einfaches Suchformular für Personen.
    Das Feld `q` wird per GET übermittelt (kein CSRF nötig).
    """

    q = forms.CharField(
        required=False,
        label=_("Suche"),
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Name, GEDCOM-ID, Geschlecht …",
                "autocomplete": "off",
            }
        ),
    )


# ----------------------------------------------------------------------
#  FamilyForm – für Familien-Datensatz
# ----------------------------------------------------------------------
class FamilyForm(ModelForm):
    """
    Standard-Formular für Familie + zwei zusätzliche Felder für das
    Heirats-Event (Roh-String, geparstes Datum und Ort).
    """

    # ---------- Virtuelle Felder ----------
    marriage_raw_date = forms.CharField(
        required=False,
        label=_("Heirats-Datum (Roh-String, z. B. '15 JUN 1890')"),
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "z. B. 15 JUN 1890"}
        ),
    )
    marriage_parsed_date = forms.DateField(
        required=False,
        label=_("Heirats-Datum (geparst)"),
        widget=_parsed_date_widget("id_marriage_raw_date"),
    )
    marriage_place = forms.ModelChoiceField(
        queryset=Place.objects.none(), 
        required=False,
        label=_("Heiratsort"),
        widget=forms.Select(attrs={'class': 'form-control select2-place'})
    )

    class Meta:
        model = Family
        fields = [
            "gedcom_id",
            "husband",
            "wife",
            "parent",  # MPTT-Hierarchie (optional)
            "notes",
            "sources",
            "entity_tags",
        ]
        widgets = {
            "gedcom_id": forms.TextInput(attrs={"class": "form-control"}),
            "husband": forms.Select(attrs={"class": "form-select"}),
            "wife": forms.Select(attrs={"class": "form-select"}),
            "parent": forms.Select(attrs={"class": "form-select"}),
            "notes": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
            "sources": forms.SelectMultiple(attrs={'class': 'form-control select2-sources'}),
        }

    # --------------------------------------------------------------
    #  Initial-Daten für die virtuellen Felder befüllen
    # --------------------------------------------------------------
    def __init__(self, *args, tree_id=None, **kwargs):
        super().__init__(*args, **kwargs)

        # 1. Versuche die tree_id aus den View-Argumenten zu holen
        current_tree_id = tree_id
        
        # 2. Fallback: Wenn wir bearbeiten (Update), hat die Instanz selbst eine tree_id
        if not current_tree_id and self.instance and self.instance.pk:
            current_tree_id = self.instance.gedcom_tree_id

        # 3. Dropdowns auf den aktuellen Baum beschränken (kein Cross-Tree-POST)
        if current_tree_id:
            self.fields["husband"].queryset = Individual.objects.filter(gedcom_tree_id=current_tree_id)
            self.fields["wife"].queryset = Individual.objects.filter(gedcom_tree_id=current_tree_id)
            if "parent" in self.fields:
                self.fields["parent"].queryset = Family.objects.filter(gedcom_tree_id=current_tree_id)
            if "sources" in self.fields:
                self.fields["sources"].queryset = Source.objects.filter(gedcom_tree_id=current_tree_id)
        else:
            self.fields["husband"].queryset = Individual.objects.none()
            self.fields["wife"].queryset = Individual.objects.none()
            if "parent" in self.fields:
                self.fields["parent"].queryset = Family.objects.none()
            if "sources" in self.fields:
                self.fields["sources"].queryset = Source.objects.none()

        marriage_ev = self.instance.marriage_event if self.instance.pk else None
        if marriage_ev:
            self.fields["marriage_raw_date"].initial = marriage_ev.raw_date
            self.fields["marriage_parsed_date"].initial = marriage_ev.parsed_date
            self.fields["marriage_place"].initial = marriage_ev.place
        _bind_ajax_place_field(
            self,
            "marriage_place",
            current_tree_id,
            marriage_ev.place if marriage_ev else None,
        )

        bind_entity_tag_field(self, current_tree_id)

    def clean(self):
        cleaned = super().clean()
        cleaned["marriage_raw_date"] = synced_raw_date(
            cleaned.get("marriage_parsed_date"),
            cleaned.get("marriage_raw_date"),
            self.fields["marriage_parsed_date"].initial,
        )
        return cleaned

    # --------------------------------------------------------------
    #  Hilfsmethode: MARR-Event holen oder neu anlegen
    # --------------------------------------------------------------
    @staticmethod
    def _get_or_create_marriage_event(family: Family) -> Event:
        ev = family.events.filter(event_type__tag="MARR").first()
        if not ev:
            event_type, _ = EventType.objects.get_or_create(
                tag="MARR",
                defaults={
                    "name": "Marriage",
                    "category": EventType.Category.FAMILY,
                },
            )
            ev = Event.objects.create(
                family=family,
                event_type=event_type,
                gedcom_tree=family.gedcom_tree,
            )
        return ev

    # --------------------------------------------------------------
    #  Override save() – speichert die virtuellen Felder in das Event
    # --------------------------------------------------------------
    def save(self, commit=True):
        family = super().save(commit=False)  # speichert Family-Stammdaten

        if commit:
            family.save()
            self.save_m2m()  # Sources-ManyToMany

        # ----- Heirats-Daten schreiben / ggf. Event löschen ----------
        raw = self.cleaned_data.get("marriage_raw_date")
        parsed = self.cleaned_data.get("marriage_parsed_date")
        place = self.cleaned_data.get("marriage_place")

        if raw or parsed or place:
            ev = self._get_or_create_marriage_event(family)
            ev.raw_date = raw or ""
            ev.parsed_date = parsed
            ev.place = place  # FK — None clears; never assign ""
            ev.save()
        else:
            # wenn alle Felder leer sind, entfernen wir ggf. das Event
            Event.objects.filter(
                family=family,
                event_type__tag='MARR',
            ).delete()

        return family


# ----------------------------------------------------------------------
#  ChildFamilyLinkForm – Kind-zu-Familie-Verknüpfung
# ----------------------------------------------------------------------
class ChildFamilyLinkForm(ModelForm):
    class Meta:
        model = ChildFamilyLink
        fields = ["child", "family", "relationship_type"]
        widgets = {
            "child": forms.Select(attrs={"class": "form-control select2-individuals"}),
            "family": forms.Select(attrs={"class": "form-select"}),
            "relationship_type": forms.Select(attrs={"class": "form-select"}),
        }

    def __init__(self, *args, tree_id=None, family=None, **kwargs):
        super().__init__(*args, **kwargs)
        current_tree_id = tree_id
        if not current_tree_id and self.instance and self.instance.pk:
            # Prefer family tree, fall back to child tree
            if self.instance.family_id:
                current_tree_id = self.instance.family.gedcom_tree_id
            elif self.instance.child_id:
                current_tree_id = self.instance.child.gedcom_tree_id
        if family is not None and not current_tree_id:
            current_tree_id = family.gedcom_tree_id

        child_qs = Individual.objects.none()
        family_qs = Family.objects.none()
        if current_tree_id:
            child_qs = Individual.objects.filter(gedcom_tree_id=current_tree_id)
            family_qs = Family.objects.filter(gedcom_tree_id=current_tree_id)

        if family is not None:
            exclude_ids = [
                pk
                for pk in (
                    family.husband_id,
                    family.wife_id,
                    *family.children.values_list("child_id", flat=True),
                )
                if pk
            ]
            if self.instance and self.instance.child_id:
                exclude_ids = [pk for pk in exclude_ids if pk != self.instance.child_id]
            child_qs = child_qs.exclude(pk__in=exclude_ids)
            self.fields["family"].queryset = family_qs
            self.fields["family"].widget = forms.HiddenInput()
            self.fields["family"].initial = family.pk
        else:
            self.fields["family"].queryset = family_qs

        self.fields["child"].queryset = child_qs
        selected = []
        if self.instance and self.instance.child_id:
            selected = [self.instance.child]
        elif self.is_bound:
            posted = self.data.get(self.add_prefix("child"))
            if posted:
                hit = child_qs.filter(pk=posted).first()
                if hit:
                    selected = [hit]
        empty_label = self.fields["child"].empty_label or "---------"
        self.fields["child"].widget.choices = [("", empty_label)] + [
            (obj.pk, str(obj)) for obj in selected
        ]


class FamilyAssignSpouseForm(forms.Form):
    individual = forms.ModelChoiceField(
        queryset=Individual.objects.none(),
        label=_("Person"),
        widget=forms.Select(attrs={"class": "form-control select2-individuals"}),
    )

    def __init__(self, *args, tree_id=None, family=None, role=None, **kwargs):
        super().__init__(*args, **kwargs)
        qs = Individual.objects.none()
        if tree_id:
            qs = Individual.objects.filter(gedcom_tree_id=tree_id)
        exclude_ids = []
        if family is not None:
            if role == "husband" and family.wife_id:
                exclude_ids.append(family.wife_id)
            elif role == "wife" and family.husband_id:
                exclude_ids.append(family.husband_id)
            exclude_ids.extend(
                pk for pk in family.children.values_list("child_id", flat=True) if pk
            )
        if exclude_ids:
            qs = qs.exclude(pk__in=exclude_ids)
        self.fields["individual"].queryset = qs
        selected = []
        if self.is_bound:
            posted = self.data.get("individual")
            if posted:
                hit = qs.filter(pk=posted).first()
                if hit:
                    selected = [hit]
        empty_label = "---------"
        self.fields["individual"].widget.choices = [("", empty_label)] + [
            (obj.pk, str(obj)) for obj in selected
        ]


# ----------------------------------------------------------------------
#  MediaObjectForm – für Bilder
# ----------------------------------------------------------------------
class MediaObjectForm(forms.ModelForm):
    """
    Formular zum Hochladen eines Bildes (oder anderer Medien) und zur
    Zuordnung zu einer oder mehreren Personen.
    """

    class Meta:
        model = MediaObject
        fields = [
            "gedcom_id",
            "title",
            "file",
            "description",
            "category",
            "individuals",
            "families",
            "sources",
            "events",
            "places",
            "entity_tags",
            "is_portrait",
            "is_private"
        ]
        widgets = {
            "gedcom_id": forms.TextInput(attrs={"class": "form-control"}),
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "file": forms.ClearableFileInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
            "category": forms.Select(attrs={'class': 'form-select'}),
            'individuals': forms.SelectMultiple(attrs={'class': 'form-control select2-individuals'}),
            'sources': forms.SelectMultiple(attrs={'class': 'form-control select2-sources'}),
            'events': forms.SelectMultiple(attrs={'class': 'form-control select2-events'}),
            "families": forms.SelectMultiple(attrs={'class': 'form-control select2-families'}),
            "places": forms.SelectMultiple(attrs={'class': 'form-control select2-places'}),
            "is_portrait": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_private": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    # Füge tree_id als optionalen Parameter hinzu, um Daten-Leaks zu verhindern!
    def __init__(self, *args, person=None, family=None, source=None, event=None, place=None, tree_id=None, **kwargs):
        
        # 🔥 DER FIX FÜRS ANLEGEN: Wir setzen die initial-Werte VOR dem super() Aufruf!
        # So weiß Django direkt beim Aufbau des Formulars, was markiert sein soll.
        initial = kwargs.get('initial', {})
        if person: initial['individuals'] = [person.pk]
        if family: initial['families'] = [family.pk]
        if source: initial['sources'] = [source.pk]
        if event: initial['events'] = [event.pk]
        if place: initial['places'] = [place.pk]
        kwargs['initial'] = initial

        super().__init__(*args, **kwargs)

        # 1. SICHERHEIT: Finde heraus, in welchem Baum wir uns befinden
        current_tree_id = tree_id
        if person:
            current_tree_id = person.gedcom_tree_id
        elif family:
            current_tree_id = family.gedcom_tree_id
        elif source:
            current_tree_id = source.gedcom_tree_id
        elif event:
            current_tree_id = event.gedcom_tree_id
        elif place:
            current_tree_id = place.gedcom_tree_id
        elif self.instance and self.instance.pk:
            current_tree_id = self.instance.gedcom_tree_id

        # 2. QUERYSETS FILTERN & PERFORMANCE-HACK: 
        if current_tree_id:
            # --- Individuals ---
            self.fields["individuals"].queryset = Individual.objects.filter(gedcom_tree_id=current_tree_id)
            sel_inds = list(self.instance.individuals.all()) if self.instance and self.instance.pk else []
            if person and person not in sel_inds:
                sel_inds.append(person)
            
            # HTML-Optionen NUR für die ausgewählten/vorselektierten bauen
            self.fields["individuals"].widget.choices = [
                (obj.id, f"{obj.given_name} {obj.surname} ({obj.gedcom_id})") for obj in sel_inds
            ]

            # --- Families ---
            if "families" in self.fields:
                self.fields["families"].queryset = Family.objects.filter(gedcom_tree_id=current_tree_id)
                sel_fams = list(self.instance.families.all()) if self.instance and self.instance.pk else []
                if family and family not in sel_fams:
                    sel_fams.append(family)
                    
                self.fields["families"].widget.choices = [
                    (obj.id, f"{obj} ({obj.gedcom_id})") for obj in sel_fams
                ]

            # --- Sources ---
            if "sources" in self.fields:
                self.fields["sources"].queryset = Source.objects.filter(gedcom_tree_id=current_tree_id)
                sel_srcs = list(self.instance.sources.all()) if self.instance and self.instance.pk else []
                if source and source not in sel_srcs:
                    sel_srcs.append(source)
                    
                self.fields["sources"].widget.choices = [
                    (obj.id, f"{obj.title} ({obj.gedcom_id})") for obj in sel_srcs
                ]

            # --- Events ---
            if "events" in self.fields:
                self.fields["events"].queryset = Event.objects.filter(gedcom_tree_id=current_tree_id)
                sel_evts = list(self.instance.events.all()) if self.instance and self.instance.pk else []
                if event and event not in sel_evts:
                    sel_evts.append(event)
                    
                self.fields["events"].widget.choices = [
                    (obj.id, f"{obj.event_type.name if obj.event_type else 'Event'} - {obj.parsed_date or obj.raw_date or ''}") 
                    for obj in sel_evts
                ]

            # --- Places ---
            if "places" in self.fields:
                self.fields["places"].queryset = Place.objects.filter(gedcom_tree_id=current_tree_id)
                sel_places = list(self.instance.places.all()) if self.instance and self.instance.pk else []
                if place and place not in sel_places:
                    sel_places.append(place)

                self.fields["places"].widget.choices = [
                    (obj.id, obj.name) for obj in sel_places
                ]
        else:
            # Fallback (bleibt wie vorher)
            self.fields["individuals"].queryset = Individual.objects.none()
            if "families" in self.fields: self.fields["families"].queryset = Family.objects.none()
            if "sources" in self.fields: self.fields["sources"].queryset = Source.objects.none()
            if "events" in self.fields: self.fields["events"].queryset = Event.objects.none()
            if "places" in self.fields: self.fields["places"].queryset = Place.objects.none() 

        bind_entity_tag_field(self, current_tree_id) 

    # ------------------------------------------------------------------
    # Überschreiben von save() – Portrait-Logik sicher ausführen
    # ------------------------------------------------------------------
    def save(self, commit=True):
        media = super().save(commit=False)

        if commit:
            media.save()  # Speichert das Bild (gibt ihm eine ID)
            self.save_m2m()  # Speichert die Personen & Quellen in der Datenbank

            # WICHTIG: Erst NACHDEM save_m2m() gelaufen ist, weiß Django,
            # welche Personen mit dem Bild verknüpft sind!
            if media.is_portrait:
                for person in media.individuals.all():
                    MediaObject.objects.filter(
                        individuals=person, is_portrait=True
                    ).exclude(pk=media.pk).update(is_portrait=False)

        return media


    ALLOWED_EXTENSIONS = ALLOWED_MEDIA_EXTENSIONS
    MAX_UPLOAD_BYTES = MAX_MEDIA_UPLOAD_BYTES
    MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    MAX_IMAGE_EDGE = MAX_IMAGE_EDGE

    def clean_file(self):
        return validate_media_upload(self.cleaned_data.get("file"))


class AddExistingMediaForm(forms.Form):
    media_objects = forms.ModelMultipleChoiceField(
        queryset=MediaObject.objects.none(),
        required=True,
        label=_("Bestehende Medien suchen und auswählen"),
        # 🔥 Das Checkbox-Widget fliegt raus, Select2 kommt rein:
        widget=forms.SelectMultiple(attrs={'class': 'form-control select2-media'})
    )

    def __init__(self, *args, **kwargs):
        self.tree = kwargs.pop('tree', None)
        self.target_obj = kwargs.pop('target_obj', None) # 🔥 NEU: Nimmt Person oder Familie entgegen
        super().__init__(*args, **kwargs)
        
        if self.tree:
            qs = MediaObject.objects.filter(gedcom_tree=self.tree)
            
            # 🔥 Dynamischer Ausschluss: Wir filtern bereits verknüpfte Medien heraus!
            if self.target_obj:
                if isinstance(self.target_obj, Individual):
                    qs = qs.exclude(individuals=self.target_obj)
                elif isinstance(self.target_obj, Family):
                    qs = qs.exclude(families=self.target_obj)
                elif isinstance(self.target_obj, Source):
                    qs = qs.exclude(sources=self.target_obj)
                elif isinstance(self.target_obj, Event):
                    qs = qs.exclude(events=self.target_obj)
                elif isinstance(self.target_obj, Place):
                    qs = qs.exclude(places=self.target_obj)

            self.fields['media_objects'].queryset = qs
            
            # 🔥 Der Performance-Hack: Wir leeren die HTML-Auswahlliste!
            self.fields['media_objects'].widget.choices = []
            

class PlaceForm(forms.ModelForm):
    class Meta:
        model = Place
        fields = ['name', 'latitude', 'longitude', 'gov_id', 'entity_tags']
        widgets = {
            'name': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'z.B. Lübbecker Straße 12, Herford',
            }),
            'latitude': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.000001'}),
            'longitude': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.000001'}),
            'gov_id': forms.TextInput(
                attrs={
                    'class': 'form-control',
                    'placeholder': 'z.B. NEURCHJO94KE',
                    'autocomplete': 'off',
                }
            ),
        }

    def __init__(self, *args, tree_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        current_tree_id = tree_id
        if not current_tree_id and self.instance and self.instance.pk:
            current_tree_id = self.instance.gedcom_tree_id
        bind_entity_tag_field(self, current_tree_id)


class EventForm(forms.ModelForm):
    class Meta:
        model = Event
        fields = ['event_type', 'raw_date', 'parsed_date', 'place', 'description', 'sources', 'individual', 'family', 'entity_tags'] 
        widgets = {
            'event_type': forms.Select(attrs={'class': 'form-select'}),
            # FIX: Hieß vorher 'date_raw'
            'raw_date': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'z.B. 12 May 1850'}),
            'parsed_date': _parsed_date_widget("id_raw_date"),
            'place': forms.Select(attrs={'class': 'form-control select2-place'}),
            # Keep Django's default textarea height while letting Bootstrap use
            # the full width of the event form.
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 10}),
            'sources': forms.SelectMultiple(attrs={'class': 'form-control select2-sources'}),
        }

    def __init__(self, *args, **kwargs):
        # 1. Variablen herausziehen und löschen
        target_type = kwargs.pop('target_type', 'individual')
        tree_id = kwargs.pop('tree_id', None)
        birth_only = kwargs.pop('birth_only', False)
        
        # 2. Basis-Formular initialisieren
        super().__init__(*args, **kwargs)

        # 3. Den korrekten Stammbaum ermitteln (Priorität: Bestehendes Event > URL Parameter)
        current_tree_id = self.instance.gedcom_tree_id if self.instance and self.instance.pk else tree_id

        # 4. SECURITY FIX: Alle Dropdowns auf den aktuellen Baum filtern
        if current_tree_id:
            if 'individual' in self.fields:
                self.fields['individual'].queryset = Individual.objects.filter(gedcom_tree_id=current_tree_id).order_by('surname', 'given_name')
            if 'family' in self.fields:
                self.fields['family'].queryset = Family.objects.filter(gedcom_tree_id=current_tree_id)
            _bind_ajax_place_field(
                self,
                "place",
                current_tree_id,
                self.instance.place if self.instance else None,
            )

            # --- Quellen (Sources) filtern & optimieren ---
            if "sources" in self.fields:
                self.fields["sources"].queryset = Source.objects.filter(gedcom_tree_id=current_tree_id)
                # Bereits verknüpfte Quellen holen
                sel_srcs = list(self.instance.sources.all()) if self.instance and self.instance.pk else []
                self.fields["sources"].widget.choices = [(obj.id, f"{obj.title} ({obj.gedcom_id})") for obj in sel_srcs]
            
        else:
            # Sicherheits-Fallback: Wenn kein Baum bekannt ist, alles leeren!
            if "place" in self.fields: self.fields["place"].queryset = Place.objects.none()
            if "sources" in self.fields: self.fields["sources"].queryset = Source.objects.none()
            
            for field in ['individual', 'family', 'place', 'sources']:
                if field in self.fields:
                    self.fields[field].queryset = self.fields[field].queryset.none()

        # 5. Smart Workflow: Formular je nach Event-Ziel anpassen
        if target_type == 'individual':
            if 'family' in self.fields:
                del self.fields['family']  # Familienfeld bei Personen-Events löschen
            
            if 'individual' in self.fields:
                self.fields['individual'].required = True
                # Feld verstecken, wenn die Person bereits übergeben wurde
                if self.initial.get('individual'):
                    self.fields['individual'].widget = forms.HiddenInput()
            if 'event_type' in self.fields:
                if birth_only:
                    from .event_types import ensure_birth_event_type

                    birt = ensure_birth_event_type()
                    self.fields['event_type'].queryset = EventType.objects.filter(pk=birt.pk)
                    self.fields['event_type'].initial = birt.pk
                else:
                    self.fields['event_type'].queryset = EventType.objects.filter(
                        category__in=[EventType.Category.INDIVIDUAL, EventType.Category.BOTH]
                    ).order_by('name')
                
        elif target_type == 'family':
            from .event_types import ensure_standard_family_event_types

            ensure_standard_family_event_types()
            if 'individual' in self.fields:
                del self.fields['individual']  # Personenfeld bei Familien-Events löschen
            
            if 'family' in self.fields:
                self.fields['family'].required = True
                # Feld verstecken, wenn die Familie bereits übergeben wurde
                if self.initial.get('family'):
                    self.fields['family'].widget = forms.HiddenInput()
            if 'event_type' in self.fields:
                self.fields['event_type'].queryset = EventType.objects.filter(
                    category__in=[EventType.Category.FAMILY, EventType.Category.BOTH]
                ).order_by('name')

        bind_entity_tag_field(self, current_tree_id)

    def clean(self):
        cleaned = super().clean()
        initial_parsed = self.instance.parsed_date if self.instance and self.instance.pk else None
        cleaned["raw_date"] = synced_raw_date(
            cleaned.get("parsed_date"),
            cleaned.get("raw_date"),
            initial_parsed,
        )
        return cleaned


class EntityTagForm(forms.ModelForm):
    class Meta:
        model = EntityTag
        fields = ["name", "description", "color"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
            "color": forms.TextInput(attrs={"class": "form-control form-control-color", "type": "color"}),
        }

    def __init__(self, *args, tree_id=None, **kwargs):
        self.tree_id = tree_id
        super().__init__(*args, **kwargs)

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError(_("Name ist erforderlich."))
        tree_id = self.tree_id
        if not tree_id and self.instance and self.instance.pk:
            tree_id = self.instance.gedcom_tree_id
        if tree_id:
            qs = EntityTag.objects.filter(gedcom_tree_id=tree_id, name=name)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError(_("Diese Markierung existiert in diesem Stammbaum bereits."))
        return name

    def clean_color(self):
        color = (self.cleaned_data.get("color") or "").strip()
        if color and not color.startswith("#") and len(color) == 6:
            color = f"#{color}"
        return color.lower() if color else "#6c757d"


class EventTypeForm(forms.ModelForm):
    class Meta:
        model = EventType
        fields = ['name']
        widgets = {
            # Das Eingabefeld für den schönen Namen
            'name': forms.TextInput(attrs={'class': 'form-control'}),
        }


class SourceForm(forms.ModelForm):
    class Meta:
        model = Source
        # Adjust these fields based on exactly what is in your models.py!
        fields = ["gedcom_id", "title", "author", "publication_facts", "text"]
        labels = {
            "title": _("Titel"),
            "author": _("Autor"),
            "publication_facts": _("Publikation"),
        }
        widgets = {
            "gedcom_id": forms.TextInput(attrs={"class": "form-control"}),
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "author": forms.TextInput(attrs={"class": "form-control"}),
            "publication_facts": forms.TextInput(attrs={"class": "form-control"}),
            "text": forms.Textarea(attrs={
                "class": "form-control font-monospace",
                "rows": 12,
                "placeholder": "Wortlaut des Kirchenbucheintrags, z. B. „Am 12. März 1842 wurde getauft …“",
            }),
        }


class SourceQuickCreateForm(forms.ModelForm):
    """Compact source create used from Select2 modals (no GEDCOM-ID field)."""

    class Meta:
        model = Source
        fields = ["title", "author", "publication_facts", "text"]
        widgets = {
            "text": forms.Textarea(attrs={
                "class": "form-control",
                "rows": 6,
                "placeholder": "Wortlaut des Kirchenbucheintrags …",
            }),
        }

    def clean_title(self):
        title = (self.cleaned_data.get("title") or "").strip()
        if not title:
            raise forms.ValidationError(_("Titel ist erforderlich."))
        return title


class PlaceMergeForm(forms.Form):
    """
    Erwartet `groups` als Iterable von Tupeln:
        (key, [Place, …])
    Für jede Gruppe wird ein ChoiceField mit RadioSelect erzeugt.
    """
    def __init__(self, groups, *args, **kwargs):
        super().__init__(*args, **kwargs)

        for idx, (key, places) in enumerate(groups):
            field_name = f"master_{idx}"
            choices = [(p.id, p.name or f"Place {p.id}") for p in places]

            self.fields[field_name] = forms.ChoiceField(
                label=f"Gruppe {idx + 1}",
                choices=choices,
                widget=forms.RadioSelect,
                required=True,
            )
               
#
# --- ADMIN
#

from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm

class UserRegisterForm(UserCreationForm):
    email = forms.EmailField(required=True, widget=forms.EmailInput(attrs={'class': 'form-control'}))
    first_name = forms.CharField(required=False, widget=forms.TextInput(attrs={'class': 'form-control'}))
    last_name = forms.CharField(required=False, widget=forms.TextInput(attrs={'class': 'form-control'}))

    class Meta:
        model = User
        # Die Felder, die im Formular angezeigt werden sollen
        fields = ['username', 'email', 'first_name', 'last_name']
        
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Dem standardmäßigen Username-Feld ebenfalls die Bootstrap-Klasse geben
        self.fields['username'].widget.attrs.update({'class': 'form-control'})
 

class GedcomImportForm(forms.Form):
    """
    Formular für den Front-End-Import einer GEDCOM-Datei.
    - `gedcom_file` : UploadedFile (max. 10 MB, anpassbar)
    - `tree_name`   : Name des neuen Stammbaums, wie beim CLI-Befehl
    """
    gedcom_file = forms.FileField(
        label=_("GEDCOM-Datei"),
        help_text="Nur .ged/.gedcom-Dateien, max. 10 MB",
    )
    tree_name = forms.CharField(
        max_length=200,
        label=_("Name des Stammbaums"),
        help_text="Wie soll der neue Baum heißen?"
    )

    def clean_gedcom_file(self):
        f = self.cleaned_data["gedcom_file"]
        # optional: MIME-Check, Dateiendung, Größengrenze
        if not f.name.lower().endswith((".ged", ".gedcom")):
            raise forms.ValidationError("Bitte nur GEDCOM-Dateien (*.ged, *.gedcom) hochladen.")
        if f.size > 10 * 1024 * 1024:       # 10 MiB
            raise forms.ValidationError("Datei ist zu groß (max. 10 MiB).")
        return f


class GedcomMergeUploadForm(GedcomImportForm):
    """Upload a GEDCOM to merge into an existing tree (no new tree name)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.pop("tree_name", None)
        self.fields["gedcom_file"].widget.attrs.update({"class": "form-control"})


class TreeMembershipForm(forms.ModelForm):
    # Ein unsichtbares Feld, um das Löschen per Checkbox im Formset abzufangen
    DELETE = forms.BooleanField(required=False, widget=forms.HiddenInput(attrs={'class': 'delete-flag'}))

    class Meta:
        model = TreeMembership
        fields = ['role']
        widgets = {
            'role': forms.Select(attrs={'class': 'form-select form-select-sm'}),
        }

    def clean_role(self):
        role = self.cleaned_data.get("role")
        valid = {c.value for c in TreeMembership.Role}
        if role not in valid:
            raise forms.ValidationError(_("Ungültige Rolle."))
        return role


_SWITCH = {"class": "form-check-input", "role": "switch"}


class AppSettingsForm(forms.ModelForm):
    class Meta:
        model = AppSettings
        fields = (
            "enable_tree_query",
            "enable_ocr",
            "enable_face_recognition",
            "enable_stories",
            "enable_colorize",
        )
        widgets = {
            "enable_tree_query": forms.CheckboxInput(attrs=_SWITCH),
            "enable_ocr": forms.CheckboxInput(attrs=_SWITCH),
            "enable_face_recognition": forms.CheckboxInput(attrs=_SWITCH),
            "enable_stories": forms.CheckboxInput(attrs=_SWITCH),
            "enable_colorize": forms.CheckboxInput(attrs=_SWITCH),
        }

