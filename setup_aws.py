"""Creates the 2 DynamoDB tables and the S3 bucket.
Usage:  python setup_aws.py your-unique-bucket-name
Safe to run twice: it skips anything that already exists."""
import sys
import boto3

bucket = sys.argv[1]
session = boto3.session.Session()
region = session.region_name or "us-east-1"
ddb = session.client("dynamodb", region_name=region)
s3 = session.client("s3", region_name=region)

for table, key in [("livebar_menu", "item_id"), ("livebar_orders", "order_id")]:
    try:
        ddb.create_table(
            TableName=table,
            KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.get_waiter("table_exists").wait(TableName=table)
        print("created table", table)
    except ddb.exceptions.ResourceInUseException:
        print("table already exists:", table)

try:
    if region == "us-east-1":
        s3.create_bucket(Bucket=bucket)
    else:
        s3.create_bucket(Bucket=bucket,
                         CreateBucketConfiguration={"LocationConstraint": region})
    print("created bucket", bucket)
except s3.exceptions.BucketAlreadyOwnedByYou:
    print("bucket already exists:", bucket)

print(f"Done. Region: {region}")
