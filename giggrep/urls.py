"""Application URL routes for GigGrep."""

from django.urls import path

from giggrep import views

urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("", views.concerts_view, name="concerts"),
    path("concerts/<int:event_id>/ics/", views.event_ics_view, name="event_ics"),
    path("salles/", views.salles_view, name="salles"),
    path("salles/suivre/<int:event_id>/", views.follow_event_artist, name="follow_event_artist"),
    path("salles/etoile/<int:event_id>/", views.toggle_star_event, name="toggle_star_event"),
    path("lieux/", views.lieux_view, name="lieux"),
    path("artistes/", views.artistes_view, name="artistes"),
]
