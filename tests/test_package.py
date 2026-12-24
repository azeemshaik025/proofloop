import re
from importlib.metadata import distribution, version
from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_every_licence_notice_is_installed_with_the_package():
    for notice in (ROOT / "LICENSE", *ROOT.glob("targets/*.LICENSE")):
        assert distribution("teruji").read_text(f"licenses/{notice.relative_to(ROOT)}") == notice.read_text()


def test_the_package_asks_for_the_versions_these_tests_ran_on():
    for need in distribution("teruji").requires:
        name, pinned = re.fullmatch(r"([\w-]+)(?:\[\w+\])?==(\S+)", need).groups()
        assert version(name) == pinned


def test_every_place_that_names_a_version_names_this_one():
    # The docs name it too. They are another project, so release.yml looks at them
    for place in (ROOT / "README.md", *ROOT.glob("skills/**/*.md"), *ROOT.glob("examples/*")):
        text = place.read_text()
        for name, found in re.findall(r"(teruji(?:@|==|/blob/v)(\d+(?:\.\w+)*))", text):
            assert found == version("teruji"), f"{place}: {name}"
        # Without a version, the prompt that people read may not be what their agent gets
        assert "uvx teruji profile guide" not in text, place
