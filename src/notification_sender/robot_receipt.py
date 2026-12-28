"""Read WeCom and DingTalk robot acknowledgements without logging their bodies."""
import logging
from typing import Optional

import requests

logger = logging.getLogger(__name__)


def robot_receipt(response: requests.Response, channel: str) -> Optional[bool]:
    """Only a service error code is a definite rejection. Missing evidence stays unknown."""
    if response.status_code != 200:
        logger.warning("%s Webhook HTTP %s", channel, response.status_code)
        return None
    payload = response.json()
    code = payload.get("errcode") if isinstance(payload, dict) else None
    # JSON false and 0.0 both compare equal to Python's integer zero.
    if type(code) is not int:
        logger.warning("%s Webhook 回执无有效错误码", channel)
        return None
    if code != 0:
        logger.warning("%s Webhook 拒收，错误码 %d", channel, code)
        return False
    return True
