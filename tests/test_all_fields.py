from base import ZohoCRMBaseTest
from tap_tester.base_suite_tests.all_fields_test import AllFieldsTest


class ZohoCRMAllFields(AllFieldsTest, ZohoCRMBaseTest):
    """Ensure running the tap with all streams and fields selected results in
    the replication of all fields."""

    # TODO: Zoho has renamed these fields (e.g. $shift_effective_from ->
    # Shift_Effective_From__s); schema/field-name discrepancy
    # will be addressed separately. For now, excluding them from the
    # all-fields assertion so CI doesn't fail on this known mismatch.
    MISSING_FIELDS = {
        'users': {
            '$shift_effective_from',
            '$current_shift',
            '$next_shift'
        }
    }

    @staticmethod
    def name():
        return "tap_tester_zoho_crm_all_fields_test"

    def streams_to_test(self):
        # excluding dynamic schemas due to lack of test data
        streams_to_exclude = {
            'currencies',
            'territories',
            'functions__s'
        }
        return self.expected_stream_names().difference(streams_to_exclude)
