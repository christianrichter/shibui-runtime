"""Read the next output message from the Claude output queue."""

from __future__ import annotations

from argparse import Namespace

import pika

from shibui_runtime.constants import DEFAULT_PASS
from shibui_runtime.constants import DEFAULT_USER
from shibui_runtime.constants import OUTPUT_QUEUE


def read(args: Namespace) -> None:
    """Consume and print the next message from the output queue."""
    conn = pika.BlockingConnection(
        pika.ConnectionParameters(args.host, credentials=pika.PlainCredentials(DEFAULT_USER, DEFAULT_PASS))
    )
    ch = conn.channel()
    ch.queue_declare(queue=OUTPUT_QUEUE, durable=True)
    _method, props, body = ch.basic_get(queue=OUTPUT_QUEUE, auto_ack=True)
    if body:
        print(body.decode())
        session = (props.headers or {}).get('session_id')
        if session:
            print(f'\n--session_id: {session}')
    else:
        print('No message in queue')
    conn.close()
