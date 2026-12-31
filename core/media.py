"""Serves uploaded files (guide images, wiring diagrams, inspection photos, ALLDATA attachments).

WhiteNoise only serves static files, and the old route existed only when DEBUG was on, so uploads
returned 404 in the production image. These files are shop and customer data, so they need a staff or technician
login; a customer login gets a 403. The one exception is an inspection photo shown on a customer's
inspection portal (see shop.views).
"""
from django.views.static import serve

from .decorators import staff_or_technician_required

IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".webp")


def harden(response, name):
    """Headers that stop an uploaded file from running as a page on this site."""
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'"
    if not str(name).lower().endswith(IMAGE_EXTENSIONS):
        response["Content-Disposition"] = "attachment"
    return response


@staff_or_technician_required
def serve_media(request, path):
    from django.conf import settings

    response = serve(request, path, document_root=settings.MEDIA_ROOT)  # blocks ../ path tricks
    return harden(response, path)
