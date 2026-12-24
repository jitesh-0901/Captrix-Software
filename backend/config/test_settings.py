"""Test-only settings that keep local API test behavior predictable."""

import os

os.environ['DEBUG'] = 'True'

from .settings import *  # noqa: F403

DEBUG = True
REST_FRAMEWORK = {
    **REST_FRAMEWORK,  # noqa: F405
    'DEFAULT_PERMISSION_CLASSES': ['rest_framework.permissions.AllowAny'],
}
