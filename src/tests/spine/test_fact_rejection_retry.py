"""Rejection and publication proofs for Decision API fact adjudication."""

from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters.testing import RecordingSystemOne
from rememberstack.model import ProviderCallError
from rememberstack.spine.fact_adjudication import FactAdjudicator
from tests.fact_application_support import WriterCase
from tests.spine.test_fact_application_writer import database_engine as database_engine
from tests.spine.test_fact_application_writer import migrated_engine as migrated_engine
from tests.workers.e3_test_doubles import fact_choices
from tests.workers.e3_test_doubles import RecordingCostMeter


def test_provider_error_never_retries_in_the_same_delivery(
    database_engine: Engine,
) -> None:
    """A provider error propagates without a second call or a published answer."""
    case = WriterCase(engine=database_engine)
    case.first()
    _, app = case.stage(day=12)
    error = ProviderCallError("test drop")
    systemone = RecordingSystemOne(script=lambda _: error)
    writer = FactAdjudicator(engine=database_engine, systemone_provider=systemone)
    meter = RecordingCostMeter()

    with pytest.raises(ProviderCallError) as failure:
        writer.drain(
            deployment_id=case.dep,
            subject_entity_id=case.subject,
            meter=meter,
            call_key="test",
        )
    assert failure.value is error
    assert len(systemone.calls) == 1
    assert meter.records == []
    with database_engine.connect() as connection:
        decision, applied_at = connection.execute(
            text(
                "SELECT decision, applied_at FROM fact_applications WHERE application_id=:id"
            ),
            {"id": app},
        ).one()
    assert decision is None and applied_at is None


def test_decision_is_published_once_for_the_prepared_attempt(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A competing publication on the same CAS identity cannot write twice."""
    case = WriterCase(engine=database_engine)
    _, _, fact = case.first()
    _, app = case.stage(day=12)
    systemone = RecordingSystemOne(script=lambda _: fact_choices(match="F1"))
    writer = FactAdjudicator(engine=database_engine, systemone_provider=systemone)
    publish = writer._catalog.publish_decision
    publications = []

    def competing_publish(**kwargs: Any) -> bool:
        publications.append(kwargs["prepared"].attempt_id)
        assert publish(**kwargs)
        assert not publish(**kwargs)
        return True

    monkeypatch.setattr(writer._catalog, "publish_decision", competing_publish)
    meter = RecordingCostMeter()
    assert writer.drain(
        deployment_id=case.dep,
        subject_entity_id=case.subject,
        meter=meter,
        call_key="test",
    ) == (fact,)
    (attempt_id,) = publications
    assert meter.records == [(f"test:{app}:{attempt_id}:jev", "fact_adjudication_jev")]
    assert len(systemone.calls) == 1
    with database_engine.connect() as connection:
        decision, applied_at = connection.execute(
            text(
                "SELECT decision, applied_at FROM fact_applications WHERE application_id=:id"
            ),
            {"id": app},
        ).one()
    assert decision is None and applied_at is not None
