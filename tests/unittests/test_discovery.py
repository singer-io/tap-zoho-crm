import unittest
from unittest.mock import patch, MagicMock
from singer.catalog import Catalog

from tap_zoho_crm.discover import (
    discover,
    _apply_access_checks,
    _prune_inaccessible_children,
    _is_unsupported_module_error,
)
from tap_zoho_crm.exceptions import ZohoCRMForbiddenError, ZohoCRMBadRequestError
from tap_zoho_crm.streams import STREAMS


def _make_stream_cls(accessible=True, parent=""):
    """Helper: return a minimal stream class whose instance.check_access() returns `accessible`."""
    class _MockStreamCls:
        pass
    _MockStreamCls.parent = parent

    def __init__(self, client=None):
        pass

    def check_access(self):
        return accessible

    _MockStreamCls.__init__ = __init__
    _MockStreamCls.check_access = check_access
    return _MockStreamCls


def _make_bad_request_error(message, code):
    """Helper: build a ZohoCRMBadRequestError whose response.json() yields `code` and `message`."""
    mock_response = MagicMock()
    mock_response.json.return_value = {"code": code, "message": message}
    return ZohoCRMBadRequestError(message, mock_response)


class TestApplyAccessChecks(unittest.TestCase):
    """Tests for _apply_access_checks()."""

    def _make_schemas_and_metadata(self, stream_names=None):
        names = stream_names or list(STREAMS.keys())
        schemas = {name: {"type": "object", "properties": {}} for name in names}
        field_metadata = {name: [] for name in names}
        return schemas, field_metadata

    def test_all_streams_accessible_leaves_catalog_unchanged(self):
        """When all streams are accessible, schemas and field_metadata are unchanged."""
        client = MagicMock()
        all_names = list(STREAMS.keys())
        schemas, field_metadata = self._make_schemas_and_metadata(all_names)

        mock_streams = {name: _make_stream_cls(accessible=True) for name in all_names}

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            _apply_access_checks(client, schemas, field_metadata)

        self.assertEqual(set(schemas.keys()), set(all_names))
        self.assertEqual(set(field_metadata.keys()), set(all_names))

    def test_inaccessible_stream_removed_from_schemas(self):
        """A stream returning False from check_access is removed from schemas and field_metadata."""
        client = MagicMock()
        all_names = list(STREAMS.keys())
        schemas, field_metadata = self._make_schemas_and_metadata(all_names)

        inaccessible_name = all_names[0]
        accessible_names = all_names[1:]

        mock_streams = {
            name: _make_stream_cls(accessible=(name != inaccessible_name))
            for name in all_names
        }

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            _apply_access_checks(client, schemas, field_metadata)

        self.assertNotIn(inaccessible_name, schemas)
        self.assertNotIn(inaccessible_name, field_metadata)
        for name in accessible_names:
            self.assertIn(name, schemas)

    def test_all_parent_streams_inaccessible_raises_forbidden_error(self):
        """Raises ZohoCRMForbiddenError when no parent streams are accessible."""
        client = MagicMock()
        all_names = list(STREAMS.keys())
        schemas, field_metadata = self._make_schemas_and_metadata(all_names)

        mock_streams = {name: _make_stream_cls(accessible=False) for name in all_names}

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            with self.assertRaises(ZohoCRMForbiddenError):
                _apply_access_checks(client, schemas, field_metadata)

    def test_partial_inaccessibility_logs_warning_without_raising(self):
        """Logs a warning but does not raise when only some streams are inaccessible."""
        client = MagicMock()
        all_names = list(STREAMS.keys())
        schemas, field_metadata = self._make_schemas_and_metadata(all_names)

        inaccessible_name = all_names[0]
        mock_streams = {
            name: _make_stream_cls(accessible=(name != inaccessible_name))
            for name in all_names
        }

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            with patch("tap_zoho_crm.discover.LOGGER") as mock_logger:
                _apply_access_checks(client, schemas, field_metadata)
                mock_logger.warning.assert_called_once()
                warning_msg = mock_logger.warning.call_args[0][0]
                self.assertIn("Unauthorized streams excluded from catalog", warning_msg)

        self.assertNotIn(inaccessible_name, schemas)


class TestPruneInaccessibleChildren(unittest.TestCase):
    """Tests for _prune_inaccessible_children()."""

    def test_child_removed_when_parent_absent(self):
        """Child stream is removed from catalog when its parent has already been excluded."""
        schemas = {"child_stream": {}, "other_stream": {}}
        field_metadata = {"child_stream": [], "other_stream": []}

        mock_streams = {
            "child_stream": _make_stream_cls(parent="parent_stream"),
            "other_stream": _make_stream_cls(parent=""),
        }

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            with patch("tap_zoho_crm.discover.LOGGER") as mock_logger:
                _prune_inaccessible_children(schemas, field_metadata)
                mock_logger.warning.assert_called_once()

        self.assertNotIn("child_stream", schemas)
        self.assertNotIn("child_stream", field_metadata)
        self.assertIn("other_stream", schemas)

    def test_child_retained_when_parent_present(self):
        """Child stream is not removed when its parent is present in schemas."""
        schemas = {"parent_stream": {}, "child_stream": {}}
        field_metadata = {"parent_stream": [], "child_stream": []}

        mock_streams = {
            "parent_stream": _make_stream_cls(parent=""),
            "child_stream": _make_stream_cls(parent="parent_stream"),
        }

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            _prune_inaccessible_children(schemas, field_metadata)

        self.assertIn("child_stream", schemas)
        self.assertIn("parent_stream", schemas)

    def test_no_children_no_changes(self):
        """When no streams have a parent, schemas remain unchanged."""
        all_names = list(STREAMS.keys())
        schemas = {name: {} for name in all_names}
        field_metadata = {name: [] for name in all_names}

        # All real Zoho CRM streams have parent="" (no parent)
        _prune_inaccessible_children(schemas, field_metadata)

        self.assertEqual(set(schemas.keys()), set(all_names))


class TestDiscover(unittest.TestCase):
    """Tests for discover()."""

    def _make_mock_stream_entry(self, name):
        entry = MagicMock()
        entry.stream = name
        entry.tap_stream_id = name
        return entry

    @patch("tap_zoho_crm.discover._apply_access_checks")
    @patch("tap_zoho_crm.discover.get_dynamic_schema")
    @patch("tap_zoho_crm.discover.get_static_schemas")
    def test_discover_returns_catalog(self, mock_static, mock_dynamic, mock_access_checks):
        """discover() returns a Catalog instance containing all streams."""
        client = MagicMock()

        mock_static.return_value = (
            {"currencies": {"type": "object", "properties": {"id": {"type": "string"}}}},
            {"currencies": [{"breadcrumb": [], "metadata": {"table-key-properties": ["id"]}}]},
        )
        mock_dynamic.return_value = ({}, {})
        mock_access_checks.return_value = None  # mutates in place, nothing to remove

        catalog = discover(client)

        self.assertIsInstance(catalog, Catalog)
        self.assertEqual(len(catalog.streams), 1)
        self.assertEqual(catalog.streams[0].tap_stream_id, "currencies")

    @patch("tap_zoho_crm.discover._apply_access_checks")
    @patch("tap_zoho_crm.discover.get_dynamic_schema")
    @patch("tap_zoho_crm.discover.get_static_schemas")
    def test_discover_calls_access_checks(self, mock_static, mock_dynamic, mock_access_checks):
        """discover() calls _apply_access_checks with the client and merged schemas."""
        client = MagicMock()
        mock_static.return_value = ({"currencies": {}}, {"currencies": []})
        mock_dynamic.return_value = ({"leads": {}}, {"leads": []})
        mock_access_checks.return_value = None

        discover(client)

        mock_access_checks.assert_called_once()
        call_args = mock_access_checks.call_args[0]
        self.assertEqual(call_args[0], client)
        # Both static and dynamic schemas are merged before the check
        self.assertIn("currencies", call_args[1])
        self.assertIn("leads", call_args[1])

    @patch("tap_zoho_crm.discover._apply_access_checks")
    @patch("tap_zoho_crm.discover.get_dynamic_schema")
    @patch("tap_zoho_crm.discover.get_static_schemas")
    def test_discover_excludes_streams_removed_by_access_check(
        self, mock_static, mock_dynamic, mock_access_checks
    ):
        """Streams removed from schemas by _apply_access_checks are absent from the catalog."""
        client = MagicMock()
        mock_static.return_value = (
            {
                "currencies": {"type": "object", "properties": {"id": {"type": "string"}}},
                "users": {"type": "object", "properties": {"id": {"type": "string"}}},
            },
            {
                "currencies": [{"breadcrumb": [], "metadata": {"table-key-properties": ["id"]}}],
                "users": [{"breadcrumb": [], "metadata": {"table-key-properties": ["id"]}}],
            },
        )
        mock_dynamic.return_value = ({}, {})

        def remove_currencies(client_arg, schemas, field_metadata):
            schemas.pop("currencies", None)
            field_metadata.pop("currencies", None)

        mock_access_checks.side_effect = remove_currencies

        catalog = discover(client)

        stream_ids = [s.tap_stream_id for s in catalog.streams]
        self.assertNotIn("currencies", stream_ids)
        self.assertIn("users", stream_ids)


class TestCheckAccess(unittest.TestCase):
    """Tests for BaseStream.check_access()."""

    def _make_stream(self, parent=""):
        from tap_zoho_crm.streams.currencies import Currencies
        stream = Currencies.__new__(Currencies)
        stream.client = MagicMock()
        stream.parent = parent
        stream.url_endpoint = ""
        stream.path = "org/currencies"
        stream.http_method = "GET"
        stream.params = {}
        stream.headers = {"Accept": "application/json"}
        stream.data_payload = {}
        return stream

    def test_returns_true_when_request_succeeds(self):
        stream = self._make_stream()
        stream.client.make_request.return_value = {}

        self.assertTrue(stream.check_access())

    def test_returns_false_on_forbidden_error(self):
        stream = self._make_stream()
        stream.client.make_request.side_effect = ZohoCRMForbiddenError("403")

        self.assertFalse(stream.check_access())

    def test_returns_false_on_skippable_error_response(self):
        """
        make_request() returns (not raises) a NO_PERMISSION-style error payload
        for some Zoho errors; check_access() must still detect this and treat
        the stream as inaccessible instead of returning True.
        """
        stream = self._make_stream()
        stream.client.make_request.return_value = {
            "code": "NO_PERMISSION", "message": "permission denied"
        }

        self.assertFalse(stream.check_access())

    def test_returns_true_for_legitimate_empty_response(self):
        """A real empty/204-style response ({}) must not be mistaken for a skippable error."""
        stream = self._make_stream()
        stream.client.make_request.return_value = {}

        self.assertTrue(stream.check_access())

    def test_child_stream_always_returns_true(self):
        """Child streams bypass the access check and always return True."""
        stream = self._make_stream(parent="parent_stream")
        # make_request should never be called for child streams
        stream.client.make_request.side_effect = ZohoCRMForbiddenError("403")

        self.assertTrue(stream.check_access())
        stream.client.make_request.assert_not_called()

    def test_dynamic_modules_are_probed_for_access(self):
        """Dynamic CRM modules in schemas are probed for access during checks."""
        client = MagicMock()
        client.base_url = "https://www.zohoapis.com/crm/v8"

        # Static streams (from STREAMS): "currencies", "users", etc.
        # Dynamic modules: "Leads", "Deals", "CustomModule"
        schemas = {
            "currencies": {"type": "object", "properties": {}},
            "Leads": {"type": "object", "properties": {}},
            "Deals": {"type": "object", "properties": {}},
            "CustomModule": {"type": "object", "properties": {}},
        }
        field_metadata = {
            "currencies": [],
            "Leads": [],
            "Deals": [],
            "CustomModule": [],
        }

        mock_streams = {"currencies": _make_stream_cls(accessible=True)}

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            with patch("tap_zoho_crm.discover.LOGGER"):
                # Leads: fields OK, records OK.
                # Deals: fields forbidden (excluded before the records probe).
                # CustomModule: fields OK, records OK.
                client.make_request.side_effect = [
                    {"fields": []},  # Leads fields OK
                    {"data": []},    # Leads records OK
                    ZohoCRMForbiddenError("403"),  # Deals fields forbidden
                    {"fields": []},  # CustomModule fields OK
                    {"data": []},    # CustomModule records OK
                ]
                _apply_access_checks(client, schemas, field_metadata)

        # Deals should be removed, Leads and CustomModule retained
        self.assertIn("currencies", schemas)
        self.assertIn("Leads", schemas)
        self.assertNotIn("Deals", schemas)
        self.assertIn("CustomModule", schemas)

    def test_dynamic_module_excluded_when_records_endpoint_not_supported(self):
        """
        A module whose field-metadata describe succeeds but whose records-listing
        endpoint returns a 400 "module not supported in API" (observed code
        NOT_SUPPORTED, e.g. analytics-only modules) is excluded from the catalog
        instead of surfacing the failure during sync().
        """
        client = MagicMock()
        client.base_url = "https://www.zohoapis.com/crm/v8"

        schemas = {
            "currencies": {"type": "object", "properties": {}},
            "Email_Analytics": {"type": "object", "properties": {}},
        }
        field_metadata = {"currencies": [], "Email_Analytics": []}

        mock_streams = {"currencies": _make_stream_cls(accessible=True)}

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            with patch("tap_zoho_crm.discover.LOGGER") as mock_logger:
                client.make_request.side_effect = [
                    {"fields": []},  # describe succeeds
                    _make_bad_request_error(
                        "HTTP-error-code: 400, Error: the given module is not supported in api",
                        "NOT_SUPPORTED",
                    ),
                ]
                _apply_access_checks(client, schemas, field_metadata)
                mock_logger.warning.assert_any_call(
                    "Unauthorized Stream: %s, excluding from catalog. HTTP-Error-Message: '%s'",
                    "Email_Analytics",
                    "HTTP-error-code: 400, Error: the given module is not supported in api",
                )

        self.assertIn("currencies", schemas)
        self.assertNotIn("Email_Analytics", schemas)
        self.assertNotIn("Email_Analytics", field_metadata)

    def test_dynamic_module_other_400_is_not_masked(self):
        """
        A 400 whose error code isn't NOT_SUPPORTED is re-raised instead of being
        silently treated as a capability gap, so unrelated problems aren't masked.
        """
        client = MagicMock()
        client.base_url = "https://www.zohoapis.com/crm/v8"

        schemas = {
            "currencies": {"type": "object", "properties": {}},
            "Leads": {"type": "object", "properties": {}},
        }
        field_metadata = {"currencies": [], "Leads": []}

        mock_streams = {"currencies": _make_stream_cls(accessible=True)}

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            with patch("tap_zoho_crm.discover.LOGGER"):
                client.make_request.side_effect = [
                    {"fields": []},  # describe succeeds
                    _make_bad_request_error("Some other bad request", "INVALID_QUERY"),
                ]
                with self.assertRaises(ZohoCRMBadRequestError):
                    _apply_access_checks(client, schemas, field_metadata)

    def test_dynamic_module_records_probe_skipped_when_fields_forbidden(self):
        """When the describe probe fails, the records-endpoint probe is never made."""
        client = MagicMock()
        client.base_url = "https://www.zohoapis.com/crm/v8"

        schemas = {
            "currencies": {"type": "object", "properties": {}},
            "Deals": {"type": "object", "properties": {}},
        }
        field_metadata = {"currencies": [], "Deals": []}

        mock_streams = {"currencies": _make_stream_cls(accessible=True)}

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            with patch("tap_zoho_crm.discover.LOGGER"):
                client.make_request.side_effect = [ZohoCRMForbiddenError("403")]
                _apply_access_checks(client, schemas, field_metadata)

        self.assertEqual(client.make_request.call_count, 1)
        self.assertIn("currencies", schemas)
        self.assertNotIn("Deals", schemas)

    def test_dynamic_module_excluded_when_records_endpoint_forbidden(self):
        """
        A module whose describe probe succeeds but whose records-listing probe
        is itself forbidden (403) is excluded, distinct from the describe-probe
        403 path handled above.
        """
        client = MagicMock()
        client.base_url = "https://www.zohoapis.com/crm/v8"

        schemas = {
            "currencies": {"type": "object", "properties": {}},
            "Leads": {"type": "object", "properties": {}},
        }
        field_metadata = {"currencies": [], "Leads": []}

        mock_streams = {"currencies": _make_stream_cls(accessible=True)}

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            with patch("tap_zoho_crm.discover.LOGGER") as mock_logger:
                client.make_request.side_effect = [
                    {"fields": []},  # describe succeeds
                    ZohoCRMForbiddenError("403 on records endpoint"),
                ]
                _apply_access_checks(client, schemas, field_metadata)
                mock_logger.warning.assert_any_call(
                    "Unauthorized Stream: %s, excluding from catalog. HTTP-Error-Message: '%s'",
                    "Leads",
                    "403 on records endpoint",
                )

        self.assertIn("currencies", schemas)
        self.assertNotIn("Leads", schemas)

    def test_dynamic_module_excluded_when_describe_response_is_skippable_error(self):
        """
        A describe-probe response of {"code": "NO_PERMISSION", ...} is not raised
        by make_request(), so _probe_dynamic_modules must detect it explicitly
        and exclude the module instead of proceeding to the records probe.
        """
        client = MagicMock()
        client.base_url = "https://www.zohoapis.com/crm/v8"

        schemas = {
            "currencies": {"type": "object", "properties": {}},
            "Leads": {"type": "object", "properties": {}},
        }
        field_metadata = {"currencies": [], "Leads": []}

        mock_streams = {"currencies": _make_stream_cls(accessible=True)}

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            with patch("tap_zoho_crm.discover.LOGGER") as mock_logger:
                client.make_request.return_value = {
                    "code": "NO_PERMISSION", "message": "permission denied to access the module"
                }
                _apply_access_checks(client, schemas, field_metadata)
                mock_logger.warning.assert_any_call(
                    "Unauthorized Stream: %s, excluding from catalog. HTTP-Error-Message: '%s'",
                    "Leads",
                    "permission denied to access the module",
                )

        # Only one call: the records-probe is never reached once describe is skippable.
        self.assertEqual(client.make_request.call_count, 1)
        self.assertIn("currencies", schemas)
        self.assertNotIn("Leads", schemas)

    def test_dynamic_module_excluded_when_records_response_is_skippable_error(self):
        """
        A records-probe response of {"code": "FEATURE_NOT_ENABLED", ...} is not
        raised by make_request(), so _probe_dynamic_modules must detect it
        explicitly instead of leaving the module in the catalog.
        """
        client = MagicMock()
        client.base_url = "https://www.zohoapis.com/crm/v8"

        schemas = {
            "currencies": {"type": "object", "properties": {}},
            "Leads": {"type": "object", "properties": {}},
        }
        field_metadata = {"currencies": [], "Leads": []}

        mock_streams = {"currencies": _make_stream_cls(accessible=True)}

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            with patch("tap_zoho_crm.discover.LOGGER") as mock_logger:
                client.make_request.side_effect = [
                    {"fields": []},  # describe succeeds
                    {"code": "FEATURE_NOT_ENABLED", "message": "feature not enabled"},
                ]
                _apply_access_checks(client, schemas, field_metadata)
                mock_logger.warning.assert_any_call(
                    "Unauthorized Stream: %s, excluding from catalog. HTTP-Error-Message: '%s'",
                    "Leads",
                    "feature not enabled",
                )

        self.assertIn("currencies", schemas)
        self.assertNotIn("Leads", schemas)

    def test_dynamic_module_records_probe_accepts_legitimate_empty_response(self):
        """A real empty response (e.g. {} from 204, or {"data": []}) must not exclude the module."""
        client = MagicMock()
        client.base_url = "https://www.zohoapis.com/crm/v8"

        schemas = {
            "currencies": {"type": "object", "properties": {}},
            "Leads": {"type": "object", "properties": {}},
        }
        field_metadata = {"currencies": [], "Leads": []}

        mock_streams = {"currencies": _make_stream_cls(accessible=True)}

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            with patch("tap_zoho_crm.discover.LOGGER"):
                client.make_request.side_effect = [
                    {"fields": []},  # describe succeeds
                    {"data": []},    # legitimate empty records response
                ]
                _apply_access_checks(client, schemas, field_metadata)

        self.assertIn("currencies", schemas)
        self.assertIn("Leads", schemas)


class TestIsUnsupportedModuleError(unittest.TestCase):
    """Tests for _is_unsupported_module_error()."""

    def test_returns_false_when_no_response(self):
        """Returns False when the exception has no response attached."""
        exc = ZohoCRMBadRequestError("no response attached")
        self.assertFalse(_is_unsupported_module_error(exc))

    def test_returns_false_when_response_json_raises(self):
        """Returns False when response.json() itself raises (e.g. non-JSON body)."""
        mock_response = MagicMock()
        mock_response.json.side_effect = ValueError("not valid json")
        exc = ZohoCRMBadRequestError("bad body", mock_response)
        self.assertFalse(_is_unsupported_module_error(exc))

    def test_true_for_documented_invalid_module_response(self):
        """
        Zoho's Get Records docs state HTTP 400 INVALID_MODULE with message
        "The given module is not supported in API." for unsupported modules
        (e.g. Documents, Projects) - this is the documented capability-gap case.
        """
        exc = _make_bad_request_error(
            "The given module is not supported in API.", "INVALID_MODULE"
        )
        self.assertTrue(_is_unsupported_module_error(exc))

    def test_true_for_observed_not_supported_code_variant(self):
        """Some tenants return code NOT_SUPPORTED (not the documented INVALID_MODULE)
        for the same "not supported in API" message - both are accepted."""
        exc = _make_bad_request_error(
            "the given module is not supported in api", "NOT_SUPPORTED"
        )
        self.assertTrue(_is_unsupported_module_error(exc))

    def test_false_for_invalid_module_name(self):
        """
        INVALID_MODULE is also used for "The module name given is invalid." -
        a genuine client-side bug (e.g. a typo), which must not be masked.
        """
        exc = _make_bad_request_error(
            "The module name given is invalid.", "INVALID_MODULE"
        )
        self.assertFalse(_is_unsupported_module_error(exc))

    def test_false_for_unsupported_territory(self):
        """
        INVALID_MODULE is also used for "Territory is not supported for the
        given module." - unrelated to module-capability and must not be masked.
        """
        exc = _make_bad_request_error(
            "Territory is not supported for the given module.", "INVALID_MODULE"
        )
        self.assertFalse(_is_unsupported_module_error(exc))

    def test_false_for_unrelated_code(self):
        """A code outside the known unsupported-module set is never treated as a match."""
        exc = _make_bad_request_error(
            "the given module is not supported in api", "SOME_OTHER_CODE"
        )
        self.assertFalse(_is_unsupported_module_error(exc))


class TestUnsupportedModuleClientBoundary(unittest.TestCase):
    """
    Client-boundary test: builds a real requests.Response-like object matching
    Zoho's documented Get Records error for an unsupported module, runs it
    through the actual client.raise_for_error()/make_request() machinery to
    produce a genuinely-raised ZohoCRMBadRequestError (not a hand-built mock),
    then verifies _probe_dynamic_modules excludes the module instead of
    aborting discovery.
    """

    class _FakeResponse:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    def test_documented_unsupported_module_response_does_not_abort_discovery(self):
        from tap_zoho_crm.client import raise_for_error

        response = self._FakeResponse(400, {
            "code": "INVALID_MODULE",
            "message": "The given module is not supported in API.",
            "status": "error",
        })

        with self.assertRaises(ZohoCRMBadRequestError) as ctx:
            raise_for_error(response)
        real_exc = ctx.exception

        client = MagicMock()
        client.base_url = "https://www.zohoapis.com/crm/v8"
        client.make_request.side_effect = [{"fields": []}, real_exc]

        schemas = {
            "currencies": {"type": "object", "properties": {}},
            "Documents": {"type": "object", "properties": {}},
        }
        field_metadata = {"currencies": [], "Documents": []}
        mock_streams = {"currencies": _make_stream_cls(accessible=True)}

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            with patch("tap_zoho_crm.discover.LOGGER"):
                # Must not raise/abort discovery.
                _apply_access_checks(client, schemas, field_metadata)

        self.assertIn("currencies", schemas)
        self.assertNotIn("Documents", schemas)

    def test_invalid_module_name_response_still_aborts_discovery(self):
        """A genuinely invalid module name (same code, different message) must still propagate."""
        from tap_zoho_crm.client import raise_for_error

        response = self._FakeResponse(400, {
            "code": "INVALID_MODULE",
            "message": "The module name given is invalid.",
            "status": "error",
        })

        with self.assertRaises(ZohoCRMBadRequestError) as ctx:
            raise_for_error(response)
        real_exc = ctx.exception

        client = MagicMock()
        client.base_url = "https://www.zohoapis.com/crm/v8"
        client.make_request.side_effect = [{"fields": []}, real_exc]

        schemas = {
            "currencies": {"type": "object", "properties": {}},
            "Typo_Module": {"type": "object", "properties": {}},
        }
        field_metadata = {"currencies": [], "Typo_Module": []}
        mock_streams = {"currencies": _make_stream_cls(accessible=True)}

        with patch("tap_zoho_crm.discover.STREAMS", mock_streams):
            with patch("tap_zoho_crm.discover.LOGGER"):
                with self.assertRaises(ZohoCRMBadRequestError):
                    _apply_access_checks(client, schemas, field_metadata)


SAMPLE_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": ["null", "string"]},
        "updated_at": {"type": ["null", "string"], "format": "date-time"}
    }
}
SAMPLE_MDATA = [
    {
        "breadcrumb": [],
        "metadata": {
            "table-key-properties": ["id"],
            "forced-replication-method": "INCREMENTAL",
            "valid-replication-keys": ["updated_at"]
        }
    }
]


class TestDiscoverCatalogDetails(unittest.TestCase):

    @patch('tap_zoho_crm.discover.get_dynamic_schema')
    @patch('tap_zoho_crm.discover.get_static_schemas')
    def test_discover_returns_catalog_with_merged_streams(self, mock_static, mock_dynamic):
        """Test that discover() merges static and dynamic schemas into a Catalog."""
        mock_static.return_value = (
            {"users": SAMPLE_SCHEMA},
            {"users": SAMPLE_MDATA}
        )
        mock_dynamic.return_value = (
            {"accounts": SAMPLE_SCHEMA},
            {"accounts": SAMPLE_MDATA}
        )

        mock_client = MagicMock()
        result = discover(mock_client)

        self.assertIsInstance(result, Catalog)
        stream_ids = [s.tap_stream_id for s in result.streams]
        self.assertIn("users", stream_ids)
        self.assertIn("accounts", stream_ids)
        mock_static.assert_called_once()
        mock_dynamic.assert_called_once_with(mock_client)

    @patch('tap_zoho_crm.discover.get_dynamic_schema')
    @patch('tap_zoho_crm.discover.get_static_schemas')
    def test_discover_stream_names_are_lowercased(self, mock_static, mock_dynamic):
        """Test that stream names in catalog entries are lowercased."""
        mock_static.return_value = (
            {"Users": SAMPLE_SCHEMA},
            {"Users": SAMPLE_MDATA}
        )
        mock_dynamic.return_value = ({}, {})

        mock_client = MagicMock()
        result = discover(mock_client)

        self.assertEqual(result.streams[0].tap_stream_id, "users")

    @patch('tap_zoho_crm.discover.get_dynamic_schema')
    @patch('tap_zoho_crm.discover.get_static_schemas')
    def test_discover_raises_on_invalid_schema(self, mock_static, mock_dynamic):
        """Test that discover() logs and re-raises when Schema.from_dict fails."""
        mock_static.return_value = (
            {"bad_stream": "not_a_dict"},
            {"bad_stream": SAMPLE_MDATA}
        )
        mock_dynamic.return_value = ({}, {})

        mock_client = MagicMock()

        with patch('tap_zoho_crm.discover.Schema.from_dict', side_effect=Exception("Invalid")):
            with self.assertRaises(Exception) as ctx:
                discover(mock_client)

        self.assertIn("Invalid", str(ctx.exception))

    @patch('tap_zoho_crm.discover.get_dynamic_schema')
    @patch('tap_zoho_crm.discover.get_static_schemas')
    def test_discover_key_properties_from_metadata(self, mock_static, mock_dynamic):
        """Test that key_properties are read from metadata in the catalog entry."""
        mock_static.return_value = (
            {"currencies": SAMPLE_SCHEMA},
            {"currencies": SAMPLE_MDATA}
        )
        mock_dynamic.return_value = ({}, {})

        mock_client = MagicMock()
        result = discover(mock_client)

        self.assertEqual(result.streams[0].key_properties, ["id"])
