"""Disposable MediaMTX configuration for the authorized HLS experiment."""

import json


def relay_config(rtsp_port, hls_port, cameras, *, publisher, recorder, hls):
    settings = [
        "logLevel: info", f"rtspAddress: 127.0.0.1:{rtsp_port}", "rtspTransports: [tcp]",
        "rtspEncryption: 'no'", "rtmp: no", "webrtc: no", "srt: no", "moq: no",
        "ui: no", "api: no", "metrics: no", "pprof: no", "playback: no",
        "hls: yes", f"hlsAddress: 127.0.0.1:{hls_port}", "hlsAllowOrigins: []",
        "hlsVariant: lowLatency", "hlsAlwaysRemux: no", "hlsSegmentCount: 7",
        "hlsSegmentDuration: 1s", "hlsPartDuration: 200ms", "hlsMuxerCloseAfter: 10s",
        "hlsSegmentMaxSize: 4M", "authMethod: internal", "authInternalUsers:",
    ]
    for username, password, action in (("fixture-publisher", publisher, "publish"),
                                       ("fixture-recorder", recorder, "read"),
                                       ("fixture-hls", hls, "read")):
        settings.extend([f"  - user: {username}", f"    pass: {json.dumps(password)}",
                         "    ips: [127.0.0.1]", "    permissions:"])
        for name in cameras:
            settings.extend([f"      - action: {action}", f"        path: {json.dumps(name)}"])
    settings.append("paths:")
    settings.extend(f"  {json.dumps(name)}:" for name in cameras)
    return "\n".join(settings) + "\n"
