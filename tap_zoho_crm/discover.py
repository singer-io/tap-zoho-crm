from typing import Dict, List
import singer
from singer import metadata
from singer.catalog import Catalog, CatalogEntry, Schema
from tap_zoho_crm.schema import get_static_schemas, get_dynamic_schema
from tap_zoho_crm.client import Client
from tap_zoho_crm.streams import STREAMS
from tap_zoho_crm.exceptions import ZohoCRMForbiddenError, ZohoCRMBadRequestError

LOGGER = singer.get_logger()
NOT_SUPPORTED_ERROR_CODE = "NOT_SUPPORTED"


def _get_zoho_error_code(exc: Exception) -> str:
    """
    Safely extract the Zoho CRM error 'code' from a ZohoCRMError's underlying
    HTTP response, e.g. 'NOT_SUPPORTED'. Returns "" if unavailable.
    """
    response = getattr(exc, "response", None)
    if response is None:
        return ""
    try:
        return response.json().get("code", "").upper()
    except Exception:
        return ""


def _probe_dynamic_modules(client: Client, dynamic_modules: List[str]) -> List[str]:
    """
    Probe each dynamic CRM module for two separate capabilities: the field-metadata
    describe endpoint (permission to read the module's schema) and the records
    listing endpoint (the module actually supports being synced). A module can
    pass the first and fail the second, e.g. analytics-only modules that are
    describable but return a 400 NOT_SUPPORTED when listed as records.
    Only the NOT_SUPPORTED 400 is treated as a capability gap; any other 400
    from the records probe is re-raised since it likely indicates a genuine,
    unrelated problem that shouldn't be silently masked as inaccessibility.
    Returns the list of module names that should be excluded from the catalog.
    """
    inaccessible_modules = []
    for module_name in dynamic_modules:
        try:
            client.make_request(
                "GET",
                f"{client.base_url}/settings/fields",
                params={"module": module_name}
            )
            # Successful response indicates the module's field metadata is accessible
        except ZohoCRMForbiddenError as exc:
            LOGGER.warning(
                "Unauthorized Stream: %s, excluding from catalog. HTTP-Error-Message: '%s'",
                module_name, str(exc)
            )
            inaccessible_modules.append(module_name)
            continue

        try:
            client.make_request(
                "GET",
                f"{client.base_url}/{module_name}",
                # "fields" is required by Zoho's records-list API for these
                # modules (see IncrementalStream/FullTableStream get_records(),
                # which always sends it); "id" is always present per
                # get_dynamic_schema's guarantee, making it a safe minimal probe.
                params={"per_page": 1, "fields": "id"}
            )
            # Successful response indicates the module's records endpoint is usable
        except ZohoCRMForbiddenError as exc:
            LOGGER.warning(
                "Unauthorized Stream: %s, excluding from catalog. HTTP-Error-Message: '%s'",
                module_name, str(exc)
            )
            inaccessible_modules.append(module_name)
        except ZohoCRMBadRequestError as exc:
            if _get_zoho_error_code(exc) != NOT_SUPPORTED_ERROR_CODE:
                # Only a NOT_SUPPORTED 400 indicates a module-capability gap;
                # any other 400 is an unrelated problem and should not be masked.
                raise
            LOGGER.warning(
                "Unauthorized Stream: %s, excluding from catalog. HTTP-Error-Message: '%s'",
                module_name, str(exc)
            )
            inaccessible_modules.append(module_name)

    return inaccessible_modules


def _apply_access_checks(client: Client, schemas: dict, field_metadata: dict) -> None:
    """
    Probe each stream for read access and remove inaccessible streams
    (and their children) from schemas and field_metadata in place.
    Probes both static (STREAMS) and dynamic CRM module streams - dynamic
    module probing is handled by _probe_dynamic_modules().
    Note: check_access() always returns True for child streams, so this loop
    effectively identifies only inaccessible parent streams by design.
    Child stream removal is handled separately by _prune_inaccessible_children().
    Raises ZohoCRMForbiddenError if no parent streams are accessible.
    """
    inaccessible_streams = [
        stream_name
        for stream_name, stream_obj in STREAMS.items()
        if stream_name in schemas
        and not stream_obj(client=client).check_access()
    ]

    # Probe dynamic CRM modules (schemas not in STREAMS) for access.
    # These are discovered at runtime and may have module-level permissions.
    dynamic_modules = [
        stream_name
        for stream_name in schemas.keys()
        if stream_name not in STREAMS
    ]
    inaccessible_streams.extend(_probe_dynamic_modules(client, dynamic_modules))

    for stream_name in inaccessible_streams:
        schemas.pop(stream_name, None)
        field_metadata.pop(stream_name, None)

    inaccessible_streams.extend(_prune_inaccessible_children(schemas, field_metadata))

    if not schemas:
        raise ZohoCRMForbiddenError(
            "HTTP-error-code: 403, Error: The credentials do not \
                have 'read' access to any supported streams."
        )
    elif inaccessible_streams:
        LOGGER.warning(
            "Unauthorized streams excluded from catalog: %s",
            ", ".join(inaccessible_streams),
        )


def _prune_inaccessible_children(schemas: dict, field_metadata: dict) -> None:
    """
    Remove child streams from the catalog whose parent stream was excluded.
    Mutates schemas and field_metadata in place.
    """
    to_remove = []
    for name, stream_cls in list(STREAMS.items()):
        if name in schemas and stream_cls.parent and stream_cls.parent not in schemas:
            LOGGER.warning(
                "Stream '%s' excluded from catalog because its \
                    parent stream '%s' is not accessible.",
                name, stream_cls.parent,
            )
            schemas.pop(name, None)
            field_metadata.pop(name, None)
            to_remove.append(name)
    return to_remove


def discover(client: Client) -> Catalog:
    """
    Run the discovery mode, prepare the catalog file and return the catalog.
    Access to each stream is verified using the provided client and streams
    the credentials cannot read are excluded from the returned catalog.
    """
    static_schemas, static_field_metadata = get_static_schemas()
    dynamic_schemas, dynamic_field_metadata = get_dynamic_schema(client)

    schemas = static_schemas | dynamic_schemas
    field_metadata = static_field_metadata | dynamic_field_metadata

    _apply_access_checks(client, schemas, field_metadata)

    catalog = Catalog([])

    for stream_name, schema_dict in schemas.items():
        try:
            schema = Schema.from_dict(schema_dict)
            mdata = field_metadata[stream_name]
        except Exception as err:
            LOGGER.error(err)
            LOGGER.error("stream_name: {}".format(stream_name))
            LOGGER.error("type schema_dict: {}".format(type(schema_dict)))
            raise err

        key_properties = metadata.to_map(mdata).get((), {}).get("table-key-properties")
        stream_name = stream_name.lower()
        catalog.streams.append(
            CatalogEntry(
                stream=stream_name,
                tap_stream_id=stream_name,
                key_properties=key_properties,
                schema=schema,
                metadata=mdata,
            )
        )

    return catalog

