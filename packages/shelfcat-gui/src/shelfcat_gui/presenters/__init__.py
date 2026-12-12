"""Presenters: one per screen, pure Python. Nothing in this package imports Qt."""

from .catalogue import CataloguePresenter
from .locations import LocationsPresenter
from .photo import PhotoPresenter
from .publish import PublishPresenter
from .review import ReviewPresenter
from .shell import ShellPresenter

SCREENS = {
    "review": ReviewPresenter,
    "photo": PhotoPresenter,
    "catalogue": CataloguePresenter,
    "locations": LocationsPresenter,
    "publish": PublishPresenter,
}

__all__ = ["SCREENS", "ShellPresenter", *(p.__name__ for p in SCREENS.values())]
