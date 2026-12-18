from unittest.mock import Mock

import pytest
from dify_plugin.entities.tool import ToolRuntime
from dify_plugin.file.file import File

from tools.qa import QAChunkTool


@pytest.mark.parametrize(
    "encoding,answer",
    [("utf-8", "東京"), ("gbk", "北京"), ("latin-1", "café")],
)
def test_csv_preserves_question_and_answer_text(encoding, answer):
    csv_text = f'question,answer\n00123,NA\n00456,NULL\n00789,\n00001,"{answer}, ok"\n'
    file = Mock(spec=File, filename="qa.csv", blob=csv_text.encode(encoding))
    tool = QAChunkTool(
        runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
        session=None,
    )

    (result,) = tool.invoke({"input_file": file})

    assert result.message.variable_value["qa_chunks"] == [
        {"question": "00123", "answer": "NA"},
        {"question": "00456", "answer": "NULL"},
        {"question": "00789", "answer": ""},
        {"question": "00001", "answer": f"{answer}, ok"},
    ]
