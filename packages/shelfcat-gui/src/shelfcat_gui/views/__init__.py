"""Views: passive PySide6 widgets. They draw what a presenter hands them and forward events."""

from .catalogue import CatalogueScreen
from .locations import LocationsScreen
from .notifications import NotificationsScreen
from .photo import PhotoScreen
from .publish import PublishScreen
from .review import ReviewScreen

SCREENS = {
    "review": ("&Review", ReviewScreen),
    "photo": ("&Photos", PhotoScreen),
    "catalogue": ("&Catalogue", CatalogueScreen),
    "locations": ("&Locations", LocationsScreen),
    "publish": ("P&ublish preview", PublishScreen),
    "notifications": ("&Notifications", NotificationsScreen),
}
