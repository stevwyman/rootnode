from django.contrib.auth import views as auth_views
from django.urls import path
from . import gedcom_views
from . import report_views
from . import views

app_name = "genview"

urlpatterns = [
    # ----------------------------------------------
    # --- Trees 
    # ----------------------------------------------
    
    # 1. The Dashboard: Lists all trees the user has access to
    path("", views.TreeListView.as_view(), name="tree-list"),
    # 2. import trees
    path('gedcom/import/', views.GedcomImportView.as_view(), name='gedcom-import'),
    # 3. Tree-Specific Views:
    path('tree/<int:tree_id>/', views.TreeOverviewView.as_view(), name='tree-overview'),
    path('tree/<int:tree_id>/search/', views.GlobalSearchView.as_view(), name='global-search'),
    path('tree/<int:tree_id>/query/', views.TreeQueryView.as_view(), name='tree-query'),
    path(
        'tree/<int:tree_id>/query/execute/',
        views.TreeQueryExecuteView.as_view(),
        name='tree-query-execute',
    ),
    path(
        'tree/<int:tree_id>/reports/',
        report_views.ReportListView.as_view(),
        name='report-list',
    ),
    path(
        'tree/<int:tree_id>/reports/<slug:slug>/',
        report_views.ReportRunView.as_view(),
        name='report-run',
    ),
    path(
        'tree/<int:tree_id>/reports/<slug:slug>/pdf/',
        report_views.ReportPdfView.as_view(),
        name='report-pdf',
    ),
    path(
        'tree/<int:tree_id>/reports/<slug:slug>/preview/',
        report_views.ReportPreviewView.as_view(),
        name='report-preview',
    ),
    path('tree/<int:tree_id>/delete/', views.TreeDeleteView.as_view(), name='tree-delete'),
    path(
        'tree/<int:tree_id>/gedcom/export/',
        gedcom_views.TreeGedcomExportView.as_view(),
        name='tree-gedcom-export',
    ),
    path(
        'tree/<int:tree_id>/gedcom/merge/',
        gedcom_views.GedcomMergeUploadView.as_view(),
        name='gedcom-merge-upload',
    ),
    path(
        'tree/<int:tree_id>/gedcom/merge/match/',
        gedcom_views.GedcomMergeMatchView.as_view(),
        name='gedcom-merge-match',
    ),
    path(
        'tree/<int:tree_id>/gedcom/merge/cancel/',
        gedcom_views.GedcomMergeCancelView.as_view(),
        name='gedcom-merge-cancel',
    ),
    # 4. match users to trees and enable/disable public flag 
    path('tree/<int:tree_id>/memberships/', views.TreeMembershipManageView.as_view(), name='manage-memberships'),

        # Neue URL, die sowohl tree_id als auch individual_id erwartet
    path(
        'tree/<int:tree_id>/individual/<int:individual_id>/view/',
        views.FamilyTreeView.as_view(),
        name='family_tree_view',
    ),
    # JSON-Endpoint bekommt jetzt den gleichen Parameter-Stamm
    path(
        'tree/<int:tree_id>/individual/<int:individual_id>/json/',
        views.TreeJSONView.as_view(),
        name='family_tree_json',
    ),

    # ----------------------------------------------
    # --- persons / individuals
    # ----------------------------------------------
    path(
        "tree/<int:tree_id>/people",
        views.IndividualListView.as_view(),
        name="individual-list",
    ),
    path(
        "tree/<int:tree_id>/people/<int:pk>/",
        views.IndividualDetailView.as_view(),
        name="individual-detail",
    ),
    path(
        "tree/<int:tree_id>/people/<int:pk>/set-starting/",
        views.SetTreeStartingIndividualView.as_view(),
        name="set-starting-individual",
    ),
    path(
        "tree/<int:tree_id>/people/add/",
        views.IndividualCreateView.as_view(),
        name="individual-add",
    ),
    path(
        "tree/<int:tree_id>/people/<int:pk>/edit/",
        views.IndividualUpdateView.as_view(),
        name="individual-edit",
    ),
    path(
        "tree/<int:tree_id>/people/<int:pk>/delete/",
        views.IndividualDeleteView.as_view(),
        name="individual-delete",
    ),
    path(
        "tree/<int:tree_id>/people/<int:pk>/gedcom/export/",
        gedcom_views.IndividualGedcomExportView.as_view(),
        name="individual-gedcom-export",
    ),
    path(
        "tree/<int:tree_id>/people/search/",
        views.IndividualSearchView.as_view(),
        name="individual-search",
    ),
    path(
        "tree/<int:tree_id>/people/search/ajax/",
        views.IndividualSearchAjaxView.as_view(),
        name="individual-search-ajax",
    ),
    path(
        "tree/<int:tree_id>/people/<int:person_pk>/media/add/",
        views.MediaObjectCreateView.as_view(),
        name="media-add-for-person",
    ),
    path(
        "tree/<int:tree_id>/people/<int:person_pk>/event/add/",
        views.EventCreateView.as_view(),
        name="event-add-for-person",
    ),
    path(
        'tree/<int:tree_id>/people/<int:person_pk>/add-existing-media/', 
        views.IndividualAddExistingMediaView.as_view(), 
        name='add-existing-media-to-person'
    ),
    # ----------------------------------------------
    # --- families
    # ----------------------------------------------
    path(
        "tree/<int:tree_id>/families",
        views.FamilyListView.as_view(),
        name="family-list",
    ),
    path(
        "tree/<int:tree_id>/families/<int:pk>/",
        views.FamilyDetailView.as_view(),
        name="family-detail",
    ),
    path(
        "tree/<int:tree_id>/families/add/",
        views.FamilyCreateView.as_view(),
        name="family-add",
    ),
    path(
        "tree/<int:tree_id>/families/<int:pk>/edit/",
        views.FamilyUpdateView.as_view(),
        name="family-edit",
    ),
    path(
        "tree/<int:tree_id>/families/<int:pk>/delete/",
        views.FamilyDeleteView.as_view(),
        name="family-delete",
    ),
    path(
        'tree/<int:tree_id>/family/<int:family_pk>/media/add/', 
        views.MediaObjectCreateView.as_view(), 
        name='media-create-family'
    ),
    path(
        'tree/<int:tree_id>/family/<int:family_pk>/event/add/', 
        views.EventCreateView.as_view(), 
        name='event-add-for-family'
    ),
    path(
        'tree/<int:tree_id>/family/<int:family_pk>/add-existing-media/', 
        views.FamilyAddExistingMediaView.as_view(), 
        name='add-existing-media-to-family'
    ),
    # ----------------------------------------------
    # ---- Child-Family-Link 
    # ----------------------------------------------
    path(
        "tree/<int:tree_id>/families/<int:family_pk>/children/add/",
        views.ChildFamilyLinkCreateView.as_view(),
        name="family-add-child",
    ),
    path(
        "tree/<int:tree_id>/links/add/",
        views.ChildFamilyLinkCreateView.as_view(),
        name="link-add",
    ),
    path(
        "tree/<int:tree_id>/families/<int:family_pk>/spouse/<str:role>/unlink/",
        views.FamilyUnlinkSpouseView.as_view(),
        name="family-unlink-spouse",
    ),
    path(
        "tree/<int:tree_id>/families/<int:family_pk>/spouse/<str:role>/assign/",
        views.FamilyAssignSpouseView.as_view(),
        name="family-assign-spouse",
    ),
    path(
        "tree/<int:tree_id>/links/<int:pk>/delete/",
        views.ChildFamilyLinkDeleteView.as_view(),
        name="link-delete",
    ),
    # ----------------------------------------------
    # ---- media management 
    # ----------------------------------------------
    path(
        "tree/<int:tree_id>/media/<int:pk>/file/",
        views.ProtectedMediaFileView.as_view(),
        name="media-file",
    ),
    # Thumbnail-Variante (size = mini | small)
    path(
        "tree/<int:tree_id>/media/<int:pk>/thumb/<slug:size>/",
        views.ProtectedMediaFileView.as_view(),
        name="media-thumb",
    ),
    path(
        'tree/<int:tree_id>/media/<int:pk>/', 
        views.MediaObjectDetailView.as_view(), 
        name='media-detail'
    ),
    path(
        "tree/<int:tree_id>/media/",
        views.MediaObjectListView.as_view(),
        name="media-list",
    ),
    path(
        "tree/<int:tree_id>/media/add/",
        views.MediaObjectCreateView.as_view(),
        name="media-add",
    ),
    path(
        "tree/<int:tree_id>/media/<int:pk>/edit/",
        views.MediaObjectUpdateView.as_view(),
        name="media-edit",
    ),
    path(
        "tree/<int:tree_id>/media/<int:pk>/delete/",
        views.MediaObjectDeleteView.as_view(),
        name="media-delete",
    ),
    path(
        "tree/<int:tree_id>/media/<int:pk>/delete/<int:person_pk>/",
        views.MediaObjectUnlinkFromIndividualView.as_view(),
        name="media-delete",
    ),
    path(
        "tree/<int:tree_id>/media/<int:pk>/unlink/person/<int:person_pk>/",
        views.MediaObjectUnlinkFromIndividualView.as_view(),
        name="media-unlink-person",
    ),
    path('tree/<int:tree_id>/media/bulk-upload/', views.BulkMediaUploadView.as_view(), name='bulk-media-upload'),
    path(
        "tree/<int:tree_id>/media/face-scan/",
        views.MediaFaceScanView.as_view(),
        name="media-face-scan",
    ),
    path(
        "tree/<int:tree_id>/media/face-scan/process/",
        views.MediaFaceScanProcessView.as_view(),
        name="media-face-scan-process",
    ),
    path(
        "tree/<int:tree_id>/media/face-review/",
        views.FaceSuggestionReviewView.as_view(),
        name="face-suggestion-review",
    ),
    path(
        "tree/<int:tree_id>/media/face-data/purge/",
        views.FaceDataPurgeView.as_view(),
        name="face-data-purge",
    ),
    path(
        "tree/<int:tree_id>/media/document-suggestions/",
        views.DocumentSuggestionReviewView.as_view(),
        name="document-suggestion-review",
    ),
    path(
        "tree/<int:tree_id>/media/toggle-category/",
        views.ToggleMediaCategoryView.as_view(),
        name="media-toggle-category",
    ),

    
    # ----------------------------------------------
    # ---- event management 
    # ----------------------------------------------
    path('tree/<int:tree_id>/events/', views.EventListView.as_view(), name='event-list'),
    path('tree/<int:tree_id>/event/<int:pk>/', views.EventDetailView.as_view(), name='event-detail'),
    path(
        "tree/<int:tree_id>/event/<int:pk>/edit/",
        views.EventUpdateView.as_view(),
        name="event-edit",
    ),
    path(
        "tree/<int:tree_id>/event/<int:pk>/delete/",
        views.EventDeleteView.as_view(),
        name="event-delete",
    ),
    path(
        'tree/<int:tree_id>/event/add/person/', 
        views.EventCreateView.as_view(), {'target_type': 'individual'}, 
        name='event-create-person'
    ),
    path(
        'tree/<int:tree_id>/event/add/family/', 
        views.EventCreateView.as_view(), {'target_type': 'family'}, 
        name='event-create-family'
    ),
    path(
        'tree/<int:tree_id>/event/<int:event_pk>/media/add/', 
         views.MediaObjectCreateView.as_view(), 
         name='media-create-event'
    ),
    path(
        'tree/<int:tree_id>/event/<int:event_id>/add-existing-media/', 
        views.AddExistingMediaToEventView.as_view(), 
        name='add-existing-media-to-event',
    ),

    # EventType Administration
    path(
        "tree/<int:tree_id>/tags/",
        views.EntityTagListView.as_view(),
        name="entity-tag-list",
    ),
    path(
        "tree/<int:tree_id>/tags/entries/",
        views.EntityTagBrowseView.as_view(),
        name="entity-tag-browse",
    ),
    path(
        "tree/<int:tree_id>/tags/add/",
        views.EntityTagCreateView.as_view(),
        name="entity-tag-add",
    ),
    path(
        "tree/<int:tree_id>/tags/<int:pk>/edit/",
        views.EntityTagUpdateView.as_view(),
        name="entity-tag-edit",
    ),
    path(
        "tree/<int:tree_id>/tags/<int:pk>/delete/",
        views.EntityTagDeleteView.as_view(),
        name="entity-tag-delete",
    ),
    path(
        "tree/<int:tree_id>/tags/assign/<str:target>/<int:pk>/",
        views.EntityTagAssignView.as_view(),
        name="entity-tag-assign",
    ),
    path('event-types/', views.EventTypeListView.as_view(), name='eventtype-list'),
    path('event-types/add/', views.EventTypeCreateView.as_view(), name='eventtype-add'),
    path('event-types/<int:pk>/edit/', views.EventTypeUpdateView.as_view(), name='eventtype-edit'),
    path('event-types/<int:pk>/delete/', views.EventTypeDeleteView.as_view(), name='eventtype-delete'),
    path('event-types/<int:pk>/toggle/', views.toggle_eventtype_visibility, name='eventtype-toggle'),

    path('tree/<int:tree_id>/sources/', views.SourceListView.as_view(), name='source-list'),
    path('tree/<int:tree_id>/sources/add/', views.SourceCreateView.as_view(), name='source-create'),
    path('tree/<int:tree_id>/sources/<int:pk>/', views.SourceDetailView.as_view(), name='source-detail'),
    path('tree/<int:tree_id>/sources/<int:pk>/edit/', views.SourceUpdateView.as_view(), name='source-edit'),
    path('tree/<int:tree_id>/sources/<int:pk>/delete/', views.SourceDeleteView.as_view(), name='source-delete'),
    path('tree/<int:tree_id>/sources/<int:source_pk>/media/add/', views.MediaObjectCreateView.as_view(), name='media-create-source'),
    path(
        'tree/<int:tree_id>/source/<int:source_id>/add-existing-media/', 
        views.AddExistingMediaToSourceView.as_view(), 
        name='add-existing-media-to-source'
    ),

    # Place Management
    path('tree/<int:tree_id>/places/', views.PlaceListView.as_view(), name='place-list'),
    path('tree/<int:tree_id>/places/add/', views.PlaceCreateView.as_view(), name='place-create'),
    path('tree/<int:tree_id>/places/<int:pk>/', views.PlaceDetailView.as_view(), name='place-detail'),
    path('tree/<int:tree_id>/places/<int:place_pk>/media/add/', views.MediaObjectCreateView.as_view(), name='media-create-place'),
    path(
        'tree/<int:tree_id>/places/<int:place_id>/add-existing-media/',
        views.AddExistingMediaToPlaceView.as_view(),
        name='add-existing-media-to-place',
    ),
    path('tree/<int:tree_id>/places/<int:pk>/edit/', views.PlaceUpdateView.as_view(), name='place-edit'),
    path('tree/<int:tree_id>/places/<int:pk>/delete/', views.PlaceDeleteView.as_view(), name='place-delete'),
    path('tree/<int:tree_id>/places/cleanup/', views.PlaceDeduplicationView.as_view(), name='place-deduplication'),
    path("tree/<int:tree_id>/places/geocode/", views.PlaceGeocodeView.as_view(), name="place-geocode"),
    path("tree/<int:tree_id>/places/gov/search/", views.PlaceGovSearchView.as_view(), name="place-gov-search"),
    path("tree/<int:tree_id>/places/<int:pk>/gov/link/", views.PlaceGovLinkView.as_view(), name="place-gov-link"),
    path("tree/<int:tree_id>/places/<int:pk>/gov/unlink/", views.PlaceGovUnlinkView.as_view(), name="place-gov-unlink"),
    path("tree/<int:tree_id>/places/<int:pk>/gov/refresh/", views.PlaceGovRefreshView.as_view(), name="place-gov-refresh"),



    # API for drop-down search
    path('tree/<int:tree_id>/api/search/individuals/', views.IndividualSearchAPIView.as_view(), name='api-search-individuals'),
    path('tree/<int:tree_id>/api/search/sources/', views.SourceSearchAPIView.as_view(), name='api-search-sources'),
    path('tree/<int:tree_id>/api/search/places/', views.PlaceSearchAPIView.as_view(), name='api-search-places'),
    path('tree/<int:tree_id>/api/sources/create/', views.SourceQuickCreateAPIView.as_view(), name='api-create-source'),
    path('tree/<int:tree_id>/api/places/create/', views.PlaceQuickCreateAPIView.as_view(), name='api-create-place'),
    path('tree/<int:tree_id>/api/search/families/', views.FamilySearchAPIView.as_view(), name='api-search-families'),
    path('tree/<int:tree_id>/api/search/events/', views.EventSearchAPIView.as_view(), name='api-search-events'),
    path('tree/<int:tree_id>/api/search/media/', views.MediaSearchAPIView.as_view(), name='api-search-media'),
    path('api/search/users/', views.UserSearchAPIView.as_view(), name='api-search-users'),

    # ----------------------------------------------
    # --- User Management
    # ----------------------------------------------

    path('accounts/register/', views.RegisterView.as_view(), name='register'),
    path('admin/users/', views.UserManagementListView.as_view(), name='user-management-list'),
    path('admin/users/<int:user_id>/<str:action>/', views.UserManagementActionView.as_view(), name='user-management-action'),
    path('admin/settings/', views.AppSettingsView.as_view(), name='app-settings'),
    
    # ----------------------------------------------
    # --- ADMIN
    # ----------------------------------------------

    # Logout
    path('logout/', auth_views.LogoutView.as_view(),name='logout'),

    # Registrierung
    path('register/', views.RegisterView.as_view(), name='register'),

]
