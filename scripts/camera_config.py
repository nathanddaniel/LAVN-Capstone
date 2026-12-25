import os
from dataclasses import dataclass, field
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import quote

from dotenv import dotenv_values


STREAMS = ("stream1", "stream2")
ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


@dataclass(frozen=True)
class Camera:
    name: str
    url: str = field(repr=False)


def load_environment():
    return {**dotenv_values(ENV_FILE, encoding="utf-8-sig", interpolate=False), **os.environ}


def load_cameras(stream_override=None, *, config=None):
    if config is None:
        config = load_environment()
    stream = stream_override or config.get("LAVN_STREAM", "stream1")
    if stream not in STREAMS:
        raise ValueError("LAVN_STREAM must be stream1 or stream2")

    cameras = []
    for number in ("01", "02"):
        prefix = f"CAMERA_{number}"
        keys = [f"{prefix}_{suffix}" for suffix in ("IP", "USERNAME", "PASSWORD")]
        missing = [key for key in keys if not config.get(key)]
        if missing:
            raise ValueError(f"Missing camera settings: {', '.join(missing)}")

        address, username, password = (config[key] for key in keys)
        try:
            ip = ip_address(address.strip())
        except ValueError:
            raise ValueError(f"{prefix}_IP must be an IP address") from None
        host = f"[{ip}]" if ip.version == 6 else str(ip)
        userinfo = f"{quote(username, safe='')}:{quote(password, safe='')}"
        cameras.append(Camera(f"LAVN-Camera-{number}", f"rtsp://{userinfo}@{host}:554/{stream}"))

    return stream, cameras
