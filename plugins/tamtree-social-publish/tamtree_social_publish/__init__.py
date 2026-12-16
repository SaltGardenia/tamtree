"""Social video upload for Tamtree: a workflow's rendered video, straight to the platform.

Bring-your-own-token by design: each credential type is the user's own
developer app, and Tamtree runs no platform review of its own. Where an
unreviewed app is restricted, the upload lands private, as a draft or in an
inbox, and the node's output says where to finish.

Platforms land one at a time (planning:):

* **YouTube** — `youtube.upload_video` with the `youtube_oauth` credential.
* **Facebook** — `facebook.upload_reel` with the `meta_system_user` credential.
* **Instagram** — `instagram.upload_reel` then `instagram.publish_reel`, same
  credential, split so an approval step can sit between them.
* **TikTok** — `tiktok.upload_to_inbox` with the `tiktok_oauth` credential.
"""

from tamtree_plugin_sdk import Node

from tamtree_social_publish.credentials import (
    META_CREDENTIAL_TYPE,
    TIKTOK_CREDENTIAL_TYPE,
    YOUTUBE_CREDENTIAL_TYPE,
)
from tamtree_social_publish.facebook import FacebookUploadReelNode
from tamtree_social_publish.instagram import InstagramPublishReelNode, InstagramUploadReelNode
from tamtree_social_publish.tiktok import TikTokUploadToInboxNode
from tamtree_social_publish.youtube import YouTubeUploadVideoNode

__version__ = "0.1.0"

NODES: list[Node] = [
    YouTubeUploadVideoNode(),
    FacebookUploadReelNode(),
    InstagramUploadReelNode(),
    InstagramPublishReelNode(),
    TikTokUploadToInboxNode(),
]

__all__ = [
    "META_CREDENTIAL_TYPE",
    "NODES",
    "TIKTOK_CREDENTIAL_TYPE",
    "YOUTUBE_CREDENTIAL_TYPE",
    "FacebookUploadReelNode",
    "InstagramPublishReelNode",
    "InstagramUploadReelNode",
    "TikTokUploadToInboxNode",
    "YouTubeUploadVideoNode",
]
