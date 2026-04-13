"""RabbitMQ management API utilities."""

import base64
import json
import logging
import urllib.error
import urllib.request

from shibui_runtime.common.constants import DEFAULT_PASS
from shibui_runtime.common.constants import DEFAULT_USER

RABBITMQ_API_URL = 'http://localhost:15672/api'

log = logging.getLogger(__name__)


def get_queue_depth(queue_name: str, api_url: str = RABBITMQ_API_URL) -> int:
    """Check messages_ready via RabbitMQ management HTTP API."""
    url = f'{api_url}/queues/%2F/{queue_name}'
    credentials = base64.b64encode(f'{DEFAULT_USER}:{DEFAULT_PASS}'.encode()).decode()
    req = urllib.request.Request(url)  # noqa: S310
    req.add_header('Authorization', f'Basic {credentials}')
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310
            data = json.loads(resp.read())
            return data.get('messages_ready', 0)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return 0
        log.warning('management API error for %s: %s', queue_name, e)
        return 0
    except (urllib.error.URLError, json.JSONDecodeError) as e:
        log.warning('failed to check queue depth for %s: %s', queue_name, e)
        return 0
