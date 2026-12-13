from app.schemas import EmailObject


def sample_email(**overrides):
    data = {
        "attachments": [
            {
                "content_type": "application/pdf",
                "filename": "agenda.pdf",
                "grant_id": "grant-1",
                "id": "att-1",
                "size": 1234,
            }
        ],
        "body": "<p>Hello</p>",
        "date": 1731657600,
        "folders": ["INBOX"],
        "from": [{"email": "alice@example.com", "name": "Alice"}],
        "grant_id": "grant-1",
        "id": "msg-1",
        "object": "message",
        "snippet": "Hello",
        "starred": False,
        "subject": "Morning",
        "thread_id": "thread-1",
        "to": [{"email": "bob@example.com", "name": "Bob"}],
        "unread": True,
    }
    data.update(overrides)
    return data


def test_valid_sample_parses_with_defaults():
    email = EmailObject.model_validate(sample_email())
    assert email.from_[0].email == "alice@example.com"
    assert email.attachments[0].is_inline is False
    assert email.attachments[0].content_id is None
    assert email.bcc == [] and email.cc == [] and email.reply_to == []


def test_from_alias_input_both_ways():
    via_alias = EmailObject.model_validate(sample_email())
    data = sample_email()
    data["from_"] = data.pop("from")
    via_name = EmailObject.model_validate(data)
    assert via_alias.from_ == via_name.from_
