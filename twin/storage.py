"""Write the twin's records to InfluxDB in batches."""
from influxdb_client import InfluxDBClient, WritePrecision
from influxdb_client.client.write_api import WriteOptions


class Storage:
    def __init__(self, url: str, token: str, org: str, bucket: str):
        self.bucket = bucket
        self._client = InfluxDBClient(url=url, token=token, org=org)
        self._write = self._client.write_api(
            write_options=WriteOptions(batch_size=2000, flush_interval=500),
            error_callback=lambda conf, data, error: print(f"InfluxDB write failed: {error}", flush=True),
        )

    def write(self, records: list[dict]) -> None:
        # An empty string field is left out: InfluxDB stores it, but a pivot then puts the next row's value in its
        # place. A query sees a missing field as "not there", which is what an empty text means.
        records = [r | {"fields": {k: v for k, v in r["fields"].items() if v != ""}} for r in records]
        if records:
            self._write.write(bucket=self.bucket, record=records, write_precision=WritePrecision.S)

    def close(self) -> None:
        self._write.close()
        self._client.close()
