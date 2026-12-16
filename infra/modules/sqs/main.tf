# Module: sqs (episode 3). Inputs in variables.tf, outputs in outputs.tf.
resource "aws_sqs_queue" "dlq" {
  name                      = "ai4all-${var.env}-intake-dlq"
  message_retention_seconds = 1209600
}

resource "aws_sqs_queue" "intake" {
  name                       = "ai4all-${var.env}-intake"
  visibility_timeout_seconds = 300                 # longer than one extraction
  redrive_policy = jsonencode({ deadLetterTargetArn = aws_sqs_queue.dlq.arn, maxReceiveCount = 3 })
}

resource "aws_s3_bucket_notification" "inbound" {
  bucket = var.docs_bucket_id
  queue {
    queue_arn     = aws_sqs_queue.intake.arn
    events        = ["s3:ObjectCreated:*"]
    filter_prefix = "inbound/"
  }
}