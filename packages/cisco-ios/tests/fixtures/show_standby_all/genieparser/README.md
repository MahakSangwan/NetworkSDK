# Upstream `show standby all` samples

Copied unchanged from genieparser
(<https://github.com/CiscoTestAutomation/genieparser>, commit
`909afaccc19c9bcfd02de49d6fafd2e831a9631f`), under the Apache License 2.0 in
[LICENSE](LICENSE). Renamed `<os>_<name>.txt` from
`src/genie/libs/parser/<os>/tests/ShowStandbyAll/cli/equal/<name>_output.txt`.

No IOS device with HSRP was available when `get_hsrp_groups()` was written
(D54), so these and the ntc-templates samples are its only test data.
Expected values in the tests are ours, read off these files.

Some files carry capture artifacts a device session never returns; the tests
remove them (`device_output()` in `test_ios_hsrp.py`): a log line and the
command echo (`iosxe_golden_output4`), a trailing prompt
(`iosxe_golden_output3`), and in `iosxe_golden_output` one `State is Active`
line that lost its indentation.
