# Succeed when the input is a valid index of a model-reports-DATE release.
#
# Usage: jq -e -f model-index-valid.jq index.json
#
# These are the rules of src/hockey_model/model_report_index.schema.json. The write job runs no
# package code, so it cannot read that schema, and tests/test_model_index_jq.py keeps the two
# in step.

def hex($digits): type == "string" and test("^[0-9a-f]{\($digits)}\\z");

def instant:
  type == "string"
  and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\\.[0-9]{6}\\+00:00\\z");

def natural: type == "number" and . >= 1 and . == floor;

def exactly($names): (keys | sort) == ($names | sort);

def game:
  type == "object"
  and exactly(["game_id", "content_sha256", "as_of", "made_after_start", "start_utc"])
  and (.game_id | natural)
  and (.content_sha256 | hex(64))
  and (.as_of | instant)
  and (.made_after_start | type == "boolean")
  and (.start_utc | instant);

def build:
  type == "object"
  and exactly([
    "file", "sha256", "generated_at", "schema_version", "code_sha", "header_sha256", "games"
  ])
  and (.file | type == "string"
    and test("^model-report-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}Z\\.json\\z"))
  and (.sha256 | hex(64))
  and (.generated_at | instant)
  and (.schema_version | natural)
  and (.code_sha == null or (.code_sha | hex(40)))
  and (.header_sha256 | hex(64))
  and (.games | type == "array" and all(.[]; game));

type == "object"
and exactly(["schema_version", "date", "builds"])
and .schema_version == 1
and (.date | type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}\\z"))
and (.builds | type == "array" and length > 0 and all(.[]; build))
