import io
import json
import logging
import os
import oci
from datetime import datetime, timedelta
from fdk import response


class _ReadableBody:
    """Wrap OCI get_object HTTPResponse into a minimal file-like object for put_object.

    The OCI Python SDK's put_object expects something that looks like a file opened in binary
    mode (it checks `.mode` in some code paths).
    """

    mode = "rb"

    def __init__(self, http_response):
        self._r = http_response

    def read(self, amt=None):
        # urllib3.response.HTTPResponse supports .read(amt)
        return self._r.read(amt)

    def close(self):
        try:
            self._r.close()
        except Exception:
            pass

def handler(ctx, data: io.BytesIO = None):
    try:
        config = dict(ctx.Config() or {})
        dest_namespace = config.get("DEST_NAMESPACE")
        upload_bucket_name = config.get("DEST_BUCKET")
        offset_days = int(config.get("DAYS_OFFSET", "3"))

        if not dest_namespace or not upload_bucket_name:
            raise ValueError("Function configuration must include DEST_NAMESPACE and DEST_BUCKET.")

        reporting_namespace = 'bling'
        # Oracle-managed reporting bucket is the customer tenancy OCID.
        # Keep the code constant and drive the OCID via function config.
        reporting_bucket = config.get("REPORTING_BUCKET")
        if not reporting_bucket:
            raise ValueError("Function configuration must include REPORTING_BUCKET (tenancy OCID for CUR/FOCUS bucket)")
        target_day = datetime.now() - timedelta(days=offset_days)  # allow the upstream pipeline to finish
        prefix_file = f"FOCUS Reports/{target_day.year}/{target_day:%m}/{target_day:%d}"

        signer = oci.auth.signers.get_resource_principals_signer()
        object_storage = oci.object_storage.ObjectStorageClient(config={}, signer=signer)

        report_objects = oci.pagination.list_call_get_all_results(
            object_storage.list_objects,
            reporting_namespace,
            reporting_bucket,
            prefix=prefix_file
        )

        copied = 0
        listed = len(report_objects.data.objects or [])

        for obj in report_objects.data.objects:
            object_details = object_storage.get_object(reporting_namespace, reporting_bucket, obj.name)
            filename = obj.name.rsplit('/', 1)[-1]

            # Stream directly from source object to destination object.
            # Avoids filling /tmp (OCI Functions has limited ephemeral storage).
            object_storage.put_object(
                namespace_name=dest_namespace,
                bucket_name=upload_bucket_name,
                object_name=filename,
                put_object_body=_ReadableBody(object_details.data.raw),
            )
            copied += 1
    except (Exception, ValueError) as ex:
        logging.getLogger().exception("error processing reports")
        return response.Response(
            ctx,
            status_code=500,
            response_data=json.dumps({"message": "error processing reports", "error": str(ex)}),
            headers={"Content-Type": "application/json"},
        )
    return response.Response(
        ctx,
        response_data=json.dumps({"message": "Processed files successfully", "listed": listed, "copied": copied}),
        headers={"Content-Type": "application/json"}
    )