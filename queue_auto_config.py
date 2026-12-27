"""Public TwitchTune configuration for the closed shared-queue pilot.

Public endpoint and desktop client ID are not credentials. The separate
confidential identity ID/secret and the allowlist belong only on the server.
"""
import os
from queue_chat import normalize_endpoint

SHARED_QUEUE_ORIGIN = 'https://twitchtune-queue-public-swerrx.matveyostrovsckiy874.workers.dev'
PUBLIC_TWITCH_CLIENT_ID = '3sio0l058h1x1c72t9epzdqpg6fq3o'

def service_origin():
    candidate = os.environ.get('TWITCHTUNE_SHARED_QUEUE_ORIGIN') or SHARED_QUEUE_ORIGIN
    try:
        return normalize_endpoint(candidate) if candidate else ''
    except ValueError:
        return ''

def twitch_client_id():
    return os.environ.get('TWITCHTUNE_PUBLIC_TWITCH_CLIENT_ID') or PUBLIC_TWITCH_CLIENT_ID
