"""Every pipeline that publishes can reach YouTube, and only behind its gate."""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
PUBLISH_STAGES = {
    path.stem: stage
    for path in sorted((ROOT / "pipeline_defs").glob("*.yaml"))
    for stage in yaml.safe_load(path.read_text(encoding="utf-8"))["stages"]
    if stage["name"] == "publish"
}


@pytest.mark.parametrize("pipeline", PUBLISH_STAGES)
def test_publish_stage_offers_gated_youtube_upload(pipeline):
    stage = PUBLISH_STAGES[pipeline]
    assert "youtube_publish" in stage["tools_available"]
    assert stage["human_approval_default"] is True
    director = (ROOT / "skills" / f"{stage['skill']}.md").read_text(encoding="utf-8")
    assert "skills/meta/youtube-publish.md" in director
