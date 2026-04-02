"""Stream claude.text and claude.thinking queues to stdout."""

from __future__ import annotations

import time
from argparse import Namespace

import pika

from shibui_runtime.constants import DEFAULT_PASS
from shibui_runtime.constants import DEFAULT_USER
from shibui_runtime.constants import TEXT_QUEUE
from shibui_runtime.constants import THINKING_QUEUE


def stream(args: Namespace) -> None:
    """Poll thinking and text queues, printing chunks to stdout in real time."""
    conn = pika.BlockingConnection(
        pika.ConnectionParameters(args.host, credentials=pika.PlainCredentials(DEFAULT_USER, DEFAULT_PASS))
    )
    ch = conn.channel()
    text_res = ch.queue_declare(queue=TEXT_QUEUE, durable=True)
    think_res = ch.queue_declare(queue=THINKING_QUEUE, durable=True)
    print(
        f'Connected to {args.host} | text: {text_res.method.message_count} queued, '
        f'thinking: {think_res.method.message_count} queued',
        flush=True,
    )

    in_thinking = False
    try:
        while True:
            got_msg = False

            _method, _props, body = ch.basic_get(queue=THINKING_QUEUE, auto_ack=True)
            if body is not None:
                got_msg = True
                if not in_thinking:
                    print('\n\033[2m', end='', flush=True)  # dim
                    in_thinking = True
                print(body.decode(errors='replace'), end='', flush=True)

            _method, _props, body = ch.basic_get(queue=TEXT_QUEUE, auto_ack=True)
            if body is not None:
                got_msg = True
                if in_thinking:
                    print('\033[0m\n', end='', flush=True)  # reset
                    in_thinking = False
                print(body.decode(errors='replace'), end='', flush=True)

            if not got_msg:
                time.sleep(0.1)
    except KeyboardInterrupt:
        if in_thinking:
            print('\033[0m')
        print()
    finally:
        conn.close()
