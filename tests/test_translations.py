"""Every option the integration offers has a label, and the Repairs issues have all the texts they use."""

import json
from pathlib import Path

from custom_components.netgear_wax.const import PLATFORMS

EN = json.loads((Path(__file__).parents[1] / "custom_components" / "netgear_wax" / "translations" / "en.json").read_text())


def test_every_platform_toggle_in_the_options_has_a_label():
    labels = EN["options"]["step"]["user"]["data"]
    assert [platform for platform in PLATFORMS if platform not in labels] == []


def test_both_repairs_issues_can_show_either_job_and_either_failure():
    for issue in ("pending_changes", "committed_not_active"):
        flow = EN["issues"][issue]["fix_flow"]
        assert {"applying", "activating"} <= set(flow["progress"])
        assert {"apply_failed", "activate_failed"} <= set(flow["abort"])


def test_a_fixable_issue_has_a_fix_flow_and_no_top_level_description():
    """Home Assistant's hassfest accepts either a description or a fix_flow for an issue, never both."""
    for name, issue in EN["issues"].items():
        assert "fix_flow" in issue and "description" not in issue, name


def test_the_issue_titles_only_use_placeholders_the_helper_provides():
    import re
    for name, issue in EN["issues"].items():
        assert set(re.findall(r"\{(\w+)\}", issue["title"])) <= {"name", "count"}, name
