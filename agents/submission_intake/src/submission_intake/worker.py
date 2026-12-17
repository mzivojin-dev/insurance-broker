import email
import json
import os
import tempfile
import uuid

import boto3

from submission_intake.agent import run   # run() already queues: queue_for_review, episode 8

s3, sqs = boto3.client("s3"), boto3.client("sqs")
QUEUE = os.environ["INTAKE_QUEUE_URL"]


def handle(body: dict) -> str:
    rec = body["Records"][0]["s3"]
    raw = s3.get_object(Bucket=rec["bucket"]["name"], Key=rec["object"]["key"])["Body"].read()
    msg = email.message_from_bytes(raw)
    paths = []
    for part in msg.walk():
        if part.get_content_type() == "application/pdf":
            p = os.path.join(tempfile.mkdtemp(), part.get_filename() or "doc.pdf")
            open(p, "wb").write(part.get_payload(decode=True))
            paths.append(p)
    t = run({"file": paths[0], "attachments": paths[1:]})
    if t.error:                       # nothing was queued: raise so SQS retries, then the DLQ
        raise RuntimeError(t.error)
    return t.tool_calls[-1].result["submission_id"]   # the review_queue row, status 'pending'


def main() -> None:
    while True:
        for m in sqs.receive_message(QueueUrl=QUEUE, WaitTimeSeconds=20, MaxNumberOfMessages=1).get("Messages", []):
            handle(json.loads(m["Body"]))                 # an exception leaves it for retry, then the DLQ
            sqs.delete_message(QueueUrl=QUEUE, ReceiptHandle=m["ReceiptHandle"])


if __name__ == "__main__":
    main()