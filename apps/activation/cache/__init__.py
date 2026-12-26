"""The published template gallery: one entry shared by every organisation."""

from apps.activation.schemas import GalleryTemplate
from apps.common.cache_layer import BaseCacheRepository, Scope


class TemplateGalleryCache(BaseCacheRepository[list[GalleryTemplate]]):
    scope = Scope.GLOBAL
    domain = "agent-template-gallery"
    schema = list[GalleryTemplate]
    ttl = 3600


template_gallery_cache = TemplateGalleryCache()
