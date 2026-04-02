"""Send a prompt to the Claude input queue."""

from __future__ import annotations

from argparse import Namespace

import pika

from shibui_runtime.constants import DEFAULT_PASS
from shibui_runtime.constants import DEFAULT_USER
from shibui_runtime.constants import INPUT_QUEUE


def send(args: Namespace) -> None:
    """Publish a single prompt message to the input queue."""
    conn = pika.BlockingConnection(
        pika.ConnectionParameters(args.host, credentials=pika.PlainCredentials(DEFAULT_USER, DEFAULT_PASS))
    )
    ch = conn.channel()
    ch.queue_declare(queue=INPUT_QUEUE, durable=True)
    headers = {'session_id': args.session} if args.session else {}
    ch.basic_publish(
        exchange='',
        routing_key=INPUT_QUEUE,
        body=args.message,
        properties=pika.BasicProperties(headers=headers),
    )
    print(f'Sent: {args.message}')
    if args.session:
        print(f'Session: {args.session}')
    conn.close()
