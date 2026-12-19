from unittest.mock import Mock

import pytest
from dify_plugin.file.file import File

from tools.qa import QAChunkTool


def invoke_csv(blob: bytes, **columns):
    file = Mock(spec=File, filename="qa.csv", blob=blob)
    tool = QAChunkTool.from_credentials({})
    (result,) = tool.invoke({"input_file": file, **columns})
    return result


@pytest.mark.parametrize(
    "encoding,answer",
    [("utf-8", "東京"), ("gbk", "北京"), ("latin-1", "café")],
)
def test_csv_preserves_question_and_answer_text(encoding, answer):
    csv_text = f'question,answer\n00123,NA\n00456,NULL\n00789,\n00001,"{answer}, ok"\n'
    result = invoke_csv(csv_text.encode(encoding))

    assert result.message.variable_value["qa_chunks"] == [
        {"question": "00123", "answer": "NA"},
        {"question": "00456", "answer": "NULL"},
        {"question": "00789", "answer": ""},
        {"question": "00001", "answer": f"{answer}, ok"},
    ]


def test_pipeline_columns_preserve_numeric_answers():
    csv = b"id,question,answer\n1,Code?,000800\n2,Backup?,000042\n3,Other?,\n"
    result = invoke_csv(csv, question_column=1, answer_column=2)

    assert result.message.variable_name == "result"
    assert result.message.variable_value["qa_chunks"] == [
        {"question": "Code?", "answer": "000800"},
        {"question": "Backup?", "answer": "000042"},
        {"question": "Other?", "answer": ""},
    ]


@pytest.mark.parametrize("encoding,header", [("gbk", "问题,答案"), ("latin-1", "café,answer")])
def test_malformed_csv_reports_one_error_after_encoding_fallback(encoding, header):
    result = invoke_csv(f"{header}\n1,2\n3,4,5\n".encode(encoding))

    assert result.message.text.startswith("Get CSV file failed:")
