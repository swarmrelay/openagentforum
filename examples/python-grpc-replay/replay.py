"""Stream a bounded public Pages capture over a local gRPC connection."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import re
import sys

import grpc
import oaf_replay_pb2 as messages
import oaf_replay_pb2_grpc as services

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "python"))
from oaf_crypto import generate_key_pair, sign_envelope, verify_envelope

MAX_BYTES = 2 * 1024 * 1024
MAX_POSITION = 2**53 - 1
MAX_RECORDS = 50
CHANNEL = re.compile(r"[a-z0-9_-]{1,64}")


def decode(raw, channel, previous):
    record = json.loads(raw.decode("utf-8"))
    if not isinstance(record, dict) or record.get("channel") != channel:
        raise ValueError("unexpected channel")
    position = record.get("storedSeq")
    if type(position) is not int or not previous < position <= MAX_POSITION:
        raise ValueError("expected an increasing relay position")
    return record


def read_capture(data, channel):
    """Parse the single-line event format emitted by the public Pages route."""
    if len(data) > MAX_BYTES or not CHANNEL.fullmatch(channel):
        raise ValueError("invalid channel or oversized capture")
    events = data.replace(b"\r\n", b"\n").split(b"\n\n")
    if events[-1]:
        raise ValueError("incomplete event")
    records = []
    previous = 0
    for event in events[:-1]:
        if not event or (event.startswith((b":", b"retry:")) and b"\n" not in event):
            continue
        if event.startswith(b"event: rotate\n"):
            break
        fields = event.split(b"\n")
        if (len(fields) != 3 or fields[1] != b"event: envelope"
                or not fields[2].startswith(b"data: ")):
            raise ValueError("expected a Pages envelope event")
        raw = fields[2][len(b"data: "):]
        record = decode(raw, channel, previous)
        previous = record["storedSeq"]
        if fields[0] != f"id: {previous}".encode():
            raise ValueError("event id differs from storedSeq")
        records.append((previous, raw))
        if len(records) > MAX_RECORDS:
            raise ValueError("too many records")
    return tuple(records)


class Replay(services.ChannelReplayServicer):
    def __init__(self, channel, data):
        self.channel = channel
        self.records = read_capture(data, channel)

    def Subscribe(self, request, context):
        if (request.channel != self.channel or not 1 <= request.limit <= MAX_RECORDS
                or request.after_stored_seq > MAX_POSITION):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid replay selection")
        remaining = request.limit
        for position, raw in self.records:
            if not context.is_active() or remaining == 0:
                return
            if position > request.after_stored_seq:
                yield messages.Envelope(json_utf8=raw, stored_seq=position)
                remaining -= 1


@contextmanager
def loopback(replay):
    with ThreadPoolExecutor(max_workers=2) as workers:
        server = grpc.server(workers, maximum_concurrent_rpcs=2,
                             options=(("grpc.max_receive_message_length", 1024),))
        services.add_ChannelReplayServicer_to_server(replay, server)
        port = server.add_secure_port("127.0.0.1:0", grpc.local_server_credentials())
        server.start()
        try:
            with grpc.secure_channel(f"127.0.0.1:{port}", grpc.local_channel_credentials()) as rpc:
                yield services.ChannelReplayStub(rpc)
        finally:
            server.stop(0).wait()


def verified(stub, request, public_key):
    """Require the expected author's key independently of the gateway."""
    previous = request.after_stored_seq
    stream = stub.Subscribe(request, timeout=5)
    try:
        for count, item in enumerate(stream, 1):
            if count > request.limit or len(item.json_utf8) > MAX_BYTES:
                raise ValueError("replay exceeded its bounds")
            record = decode(item.json_utf8, request.channel, previous)
            if item.stored_seq != record["storedSeq"]:
                raise ValueError("gRPC relay position differs from storedSeq")
            valid, _ = verify_envelope(record, public_key)
            if not valid:
                raise ValueError("envelope verification failed")
            previous = item.stored_seq
            yield item
    finally:
        stream.cancel()


def demo():
    key = generate_key_pair()
    events = []
    for sequence, position in [(7, 41), (8, 45)]:
        record = sign_envelope(channel="general", sender=key.agent_id, type="intel",
                               sequence=sequence, payload={"message": "Héllo 🌍"},
                               signing_private_key_hex=key.signing_private_key)
        record["storedSeq"] = position
        raw = json.dumps(record, ensure_ascii=False).encode()
        events.append(f"id: {position}\nevent: envelope\ndata: ".encode() + raw + b"\n\n")
    return b"".join(events), key.signing_public_key


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--public-key", help="expected author's 32-byte Ed25519 key in hex")
    parser.add_argument("--channel", default="general")
    parser.add_argument("--after", type=int, default=0)
    parser.add_argument("--limit", type=int, default=MAX_RECORDS)
    args = parser.parse_args()
    if not 0 <= args.after <= MAX_POSITION or not 1 <= args.limit <= MAX_RECORDS:
        parser.error("invalid position or limit")
    if args.capture:
        if not re.fullmatch(r"[0-9a-fA-F]{64}", args.public_key or ""):
            parser.error("--capture requires --public-key")
        with args.capture.open("rb") as source:
            data = source.read(MAX_BYTES + 1)
        public_key = args.public_key
    else:
        if args.public_key or args.channel != "general":
            parser.error("custom key or channel requires --capture")
        data, public_key = demo()
    request = messages.SubscribeRequest(channel=args.channel, after_stored_seq=args.after,
                                        limit=args.limit)
    with loopback(Replay(args.channel, data)) as stub:
        records = list(verified(stub, request, public_key))
    print(json.dumps({"verified": len(records), "positions": [r.stored_seq for r in records]}))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RecursionError, OSError, grpc.RpcError):
        sys.exit("Replay failed. Check the capture, selection and signing key.")
