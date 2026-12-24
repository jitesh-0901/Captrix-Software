import os
import sys
from pathlib import Path
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

# Ensure BASE_DIR is in sys.path
sys.path.insert(0, str(BASE_DIR))

def _env_bool(name, default=False):
    value = os.environ.get(name)
    return default if value is None else value.strip().lower() in {'1', 'true', 'yes', 'on'}


DEBUG = _env_bool('DEBUG', True)
SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY') or os.environ.get(
    'SECRET_KEY', 'captrix-ai-super-secret-key-development-mode-2026'
)
if not DEBUG and (
    not os.environ.get('DJANGO_SECRET_KEY')
    or len(SECRET_KEY) < 50
    or 'development' in SECRET_KEY.lower()
):
    raise ImproperlyConfigured('Production requires a unique DJANGO_SECRET_KEY of at least 50 characters.')

ALLOWED_HOSTS = [host.strip() for host in os.environ.get('ALLOWED_HOSTS', '').split(',') if host.strip()]
if not ALLOWED_HOSTS:
    if DEBUG:
        ALLOWED_HOSTS = ['localhost', '127.0.0.1', '[::1]']
    else:
        raise ImproperlyConfigured('Set ALLOWED_HOSTS to the exact production hostnames.')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    # Third-party
    'corsheaders',
    'rest_framework',
    # Local Apps
    'apps.core',
    'apps.companies',
    'apps.ingestion',
    'apps.accounting',
    'apps.reconciliation',
    'apps.audit',
    'apps.reporting',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

USE_POSTGRES = os.environ.get('CAPTRIX_USE_POSTGRES', '').lower() in ['true', '1', 'yes'] or bool(os.environ.get('POSTGRES_DB'))

if not DEBUG:
    required_postgres_settings = ('POSTGRES_DB', 'POSTGRES_USER', 'POSTGRES_PASSWORD', 'POSTGRES_HOST', 'POSTGRES_SSLMODE')
    missing_postgres_settings = [name for name in required_postgres_settings if not os.environ.get(name)]
    if missing_postgres_settings:
        raise ImproperlyConfigured(
            'Production requires PostgreSQL and explicit settings: ' + ', '.join(missing_postgres_settings)
        )
    if not USE_POSTGRES:
        raise ImproperlyConfigured('SQLite is development-only; configure PostgreSQL for production.')
    media_root_value = os.environ.get('CAPTRIX_MEDIA_ROOT')
    if not media_root_value:
        raise ImproperlyConfigured('Production requires CAPTRIX_MEDIA_ROOT on persistent encrypted storage.')
    media_root_candidate = Path(media_root_value)
    production_media_root = media_root_candidate.resolve()
    if not media_root_candidate.is_absolute() or BASE_DIR == production_media_root or BASE_DIR in production_media_root.parents:
        raise ImproperlyConfigured('CAPTRIX_MEDIA_ROOT must be an absolute mounted path outside the application directory.')
    if os.environ.get('CAPTRIX_MEDIA_ENCRYPTION_AT_REST', '').strip().lower() not in {'1', 'true', 'yes', 'on'}:
        raise ImproperlyConfigured('Confirm encrypted media storage with CAPTRIX_MEDIA_ENCRYPTION_AT_REST=True.')

if USE_POSTGRES:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': os.environ.get('POSTGRES_DB', 'captrix_ai'),
            'USER': os.environ.get('POSTGRES_USER', 'postgres'),
            'PASSWORD': os.environ.get('POSTGRES_PASSWORD', 'postgres'),
            'HOST': os.environ.get('POSTGRES_HOST', '127.0.0.1'),
            'PORT': os.environ.get('POSTGRES_PORT', '5432'),
            'CONN_MAX_AGE': 600,
            'OPTIONS': {
                'sslmode': os.environ.get('POSTGRES_SSLMODE', 'require'),
            } if not DEBUG else {},
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
            'OPTIONS': {
                'timeout': 20,
                # Enable WAL mode, normal synchronous, 64MB cache and foreign keys for high-performance SQLite
                'init_command': 'PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA synchronous=NORMAL; PRAGMA cache_size=-64000;',
            }
        }
    }


AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATIC_ROOT = Path(os.environ.get('STATIC_ROOT', str(BASE_DIR / 'staticfiles'))).resolve()

MEDIA_URL = '/media/'
MEDIA_ROOT = Path(os.environ.get('CAPTRIX_MEDIA_ROOT', str(BASE_DIR / 'media'))).resolve()
FILE_UPLOAD_PERMISSIONS = 0o600
FILE_UPLOAD_DIRECTORY_PERMISSIONS = 0o700

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOW_CREDENTIALS = True
CORS_ALLOWED_ORIGINS = [origin.strip() for origin in os.environ.get('CORS_ALLOWED_ORIGINS', '').split(',') if origin.strip()]
if not CORS_ALLOWED_ORIGINS and DEBUG:
    CORS_ALLOWED_ORIGINS = [
        'http://localhost:3000', 'http://127.0.0.1:3000',
        'http://localhost:5173', 'http://127.0.0.1:5173',
    ]
if not CORS_ALLOWED_ORIGINS and not DEBUG:
    raise ImproperlyConfigured('Set CORS_ALLOWED_ORIGINS to the exact production frontend origins.')
CSRF_TRUSTED_ORIGINS = [origin.strip() for origin in os.environ.get('CSRF_TRUSTED_ORIGINS', '').split(',') if origin.strip()]
if not CSRF_TRUSTED_ORIGINS and not DEBUG:
    CSRF_TRUSTED_ORIGINS = CORS_ALLOWED_ORIGINS
CORS_EXPOSE_HEADERS = [
    'Content-Disposition',
    'Content-Type',
    'Content-Length',
]

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.SessionAuthentication',
        'rest_framework.authentication.BasicAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.AllowAny' if DEBUG else 'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 50,
}

# Keep Django's request limits aligned with the ingestion validator.
try:
    MAX_UPLOAD_SIZE_MB = max(1, int(os.environ.get('MAX_UPLOAD_SIZE_MB', '100')))
except ValueError as exc:
    raise ImproperlyConfigured('MAX_UPLOAD_SIZE_MB must be a positive integer.') from exc
DATA_UPLOAD_MAX_MEMORY_SIZE = MAX_UPLOAD_SIZE_MB * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = MAX_UPLOAD_SIZE_MB * 1024 * 1024

# Long-lived Audit Fieldwork Sessions (Prevents unexpected session expiration during long reviews)
SESSION_COOKIE_AGE = 86400 * 30  # 30 days persistent audit session
SESSION_COOKIE_SAMESITE = 'Lax'
SESSION_EXPIRE_AT_BROWSER_CLOSE = False
SESSION_SAVE_EVERY_REQUEST = True
CSRF_COOKIE_AGE = 86400 * 30
CSRF_COOKIE_SAMESITE = 'Lax'

# HTTPS-only defaults apply when DEBUG is disabled. Configure the proxy header
# only when the deployment proxy is trusted to overwrite X-Forwarded-Proto.
SECURE_SSL_REDIRECT = not DEBUG
# Set only when the trusted TLS proxy overwrites X-Forwarded-Proto and the
# application is unreachable except through that proxy.
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https') if (
    not DEBUG and _env_bool('CAPTRIX_TRUST_PROXY_SSL_HEADER', False)
) else None
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_HSTS_SECONDS = 0 if DEBUG else 31_536_000
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
SECURE_HSTS_PRELOAD = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'same-origin'
X_FRAME_OPTIONS = 'DENY'

LOG_LEVEL = os.environ.get('CAPTRIX_LOG_LEVEL', 'INFO').upper()
if LOG_LEVEL not in {'DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'}:
    raise ImproperlyConfigured('CAPTRIX_LOG_LEVEL must be a valid standard logging level.')
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'captrix': {
            'format': '{asctime} {levelname} {name} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'captrix',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': LOG_LEVEL,
    },
}
