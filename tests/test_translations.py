"""Every option the integration offers has a label."""

import json
from pathlib import Path

from custom_components.netgear_wax.const import PLATFORMS

EN = json.loads((Path(__file__).parents[1] / "custom_components" / "netgear_wax" / "translations" / "en.json").read_text())


def test_every_platform_toggle_in_the_options_has_a_label():
    labels = EN["options"]["step"]["user"]["data"]
    assert [platform for platform in PLATFORMS if platform not in labels] == []


