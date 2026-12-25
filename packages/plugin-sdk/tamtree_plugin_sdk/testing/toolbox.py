"""Conformance for `tamtree.toolbox_images` (contracts 2.17.0)."""

from typing import Any

import pytest
from pydantic import ValidationError

from tamtree_plugin_sdk.toolbox import ToolboxImage, ToolboxLimits, pinned_image_problem


class ToolboxImageContract:
    """Conformance for `tamtree.toolbox_images`.

    Override `make_image`. Override `params`, `hosts` and `sample_output` when
    the image's defaults do not validate or its output has a shape worth
    checking; `sample_output` should be real output captured from the tool.
    Nothing here runs the image: every member is pure."""

    def make_image(self) -> ToolboxImage:
        raise NotImplementedError("override make_image()")

    def params(self) -> dict[str, Any]:
        return {}

    def hosts(self) -> list[str]:
        return ["example.com"]

    def sample_output(self) -> str:
        return ""

    def _argv(self) -> list[str]:
        image = self.make_image()
        params = image.params_model.model_validate(self.params())
        return image.command(params=params, hosts=self.hosts())

    def test_declares_the_contract(self) -> None:
        image = self.make_image()
        assert isinstance(image, ToolboxImage)
        assert isinstance(image.name, str) and image.name
        assert isinstance(image.license, str) and image.license
        assert image.network in ("none", "targets")
        assert isinstance(image.intrusive, bool)
        assert isinstance(image.limits, ToolboxLimits)

    def test_image_is_pinned_by_digest(self) -> None:
        """A tag can be moved after the image was vetted; a digest cannot."""
        assert pinned_image_problem(self.make_image().image) is None

    def test_params_refuse_unknown_settings(self) -> None:
        """Every setting that reaches the argv is one the model declares."""
        image = self.make_image()
        with pytest.raises(ValidationError):
            image.params_model.model_validate({**self.params(), "__undeclared__": "x"})

    def test_command_is_a_pure_list_of_strings(self) -> None:
        argv = self._argv()
        assert argv and all(isinstance(arg, str) for arg in argv)
        assert argv == self._argv()

    def test_parse_reads_its_own_output(self) -> None:
        items = self.make_image().parse(self.sample_output())
        assert isinstance(items, list)
        assert all(isinstance(item, dict) for item in items)

    def test_parse_survives_junk(self) -> None:
        """Output is the tool's, and the tool ran against a host nobody vetted:
        a stray line or broken JSON is skipped, never an exception."""
        junk = "not json\n{broken\n[1, 2]\n" + "x" * 300_000 + "\n"
        items = self.make_image().parse(junk + self.sample_output())
        assert isinstance(items, list)
