# Upstream `show standby` samples

Copied unchanged from ntc-templates
(<https://github.com/networktocode/ntc-templates>, `tests/cisco_ios/show_standby/`,
commit `5fe5569a3022ccae08d0656d9b8782ee248084aa`), under the Apache License
2.0 in [LICENSE](LICENSE).

`show standby` prints groups in the same layout as `show standby all`, which
`get_hsrp_groups()` sends (D54). Between them they have secondary virtual
IPs, tracked objects and interfaces, preempt delays, a text authentication
key (which `get_hsrp_groups_raw()` must mask) and the older `IP redundancy
name` line.
