import pytest
from pydantic import ValidationError
from src.schemas.chatting import ChatDecision, ChatReply
from src.schemas.specialist import SpecialistResult, SpecialistReport, ToolResult

TASK = dict(request='Analyze stock', context='', email_requested=False,
            recipient_email=None, proposal_id=None)

@pytest.mark.parametrize('values', [
    {'needs_work':True}, {'needs_work':False}, {'needs_work':False,'reply':' '},
    {'needs_work':True,'task':TASK,'reply':'Hello'},
    {'needs_work':False,'reply':'Hello','task':TASK},
    {'needs_work':True,'task':{**TASK,'request':' '},'reply':None},
    {'needs_work':True,'reply':None,'task':None},
])
def test_invalid_chat_decisions(values):
    with pytest.raises(ValidationError):
        ChatDecision(**values)


PLAN = dict(resume_plan_id=None, replace_blocked_plan=False, saved_email_action=None)


def test_valid_chat_decisions():
    # Requirement change: the blocked-plan fields are required in every decision.
    assert ChatDecision(needs_work=True,task=TASK,reply=None,**PLAN).task==TASK
    assert ChatDecision(needs_work=False,reply='Hello',task=None,**PLAN).reply=='Hello'
    # The graph decides when an empty final reply is allowed.
    assert ChatDecision(needs_work=False,reply=' ',task=None,**PLAN).reply==' '
    assert ChatDecision(needs_work=True,task=TASK,reply=None,resume_plan_id='plan-1',
                        replace_blocked_plan=False,saved_email_action=None).resume_plan_id=='plan-1'
    # A saved-email action is a code path, so it carries no task and no reply.
    assert ChatDecision(needs_work=False,task=None,reply=None,resume_plan_id=None,
                        replace_blocked_plan=False,saved_email_action='send'
                        ).saved_email_action=='send'


@pytest.mark.parametrize('values', [
    dict(needs_work=True,task=TASK,reply=None,resume_plan_id=None,
         replace_blocked_plan=False,saved_email_action='send'),
    dict(needs_work=False,task=None,reply=None,resume_plan_id='plan-1',
         replace_blocked_plan=False,saved_email_action='discard'),
])
def test_saved_email_action_cannot_delegate(values):
    with pytest.raises(ValidationError):
        ChatDecision(**values)


@pytest.mark.parametrize('resume,replace,needs_work', [('plan-1',True,True),('plan-1',False,False)])
def test_conflicting_blocked_plan_decisions_are_rejected(resume, replace, needs_work):
    with pytest.raises(ValidationError):
        ChatDecision(needs_work=needs_work, task=TASK if needs_work else None,
                     reply=None if needs_work else 'Hi', resume_plan_id=resume,
                     replace_blocked_plan=replace)


def test_chat_schema_requires_all_fields_and_forbids_extra_task_fields():
    schema = ChatDecision.model_json_schema()
    assert set(schema['required']) == set(schema['properties'])
    task_schema = schema['$defs']['TaskContext']
    assert set(task_schema['required']) == set(task_schema['properties'])
    assert task_schema['additionalProperties'] is False
    with pytest.raises(ValidationError):
        ChatDecision(needs_work=True,reply=None,task={**TASK,'unknown':True})

@pytest.mark.parametrize('status,question', [('needs_input',None),('needs_input',' '),
                                           ('completed','Why?'),('failed','Why?')])
def test_invalid_specialist_questions(status,question):
    with pytest.raises(ValidationError):
        SpecialistResult(status=status,summary='Result',question=question)


def test_tool_outputs_and_status_are_code_owned():
    rows=[ToolResult(tool_call_id=str(i),tool_name='query_inventory',status=status,output=output)
          for i,status,output in [(1,'error','Not found'),(2,'success',[])]]
    result=SpecialistResult(status='completed',summary='Done',question=None,tool_results=rows)
    assert len(result.tool_results)==2
    assert 'tool_results' not in SpecialistReport.model_fields
    assert 'data' not in SpecialistResult.model_fields
    assert SpecialistReport(status='needs_input',summary='Missing recipient',question='Which email?')
    with pytest.raises(ValidationError):
        ToolResult(tool_call_id='3',tool_name='send_email',status='completed',output={})


def test_report_requires_explicit_nullable_question():
    schema = SpecialistReport.model_json_schema()
    assert set(schema['required']) == set(schema['properties'])
    with pytest.raises(ValidationError):
        SpecialistReport(status='completed', summary='Done')


def test_agent_factories_own_tools_and_response_schemas(monkeypatch):
    from src.agents import analysis, email, chatting, orchestrator
    from src.schemas.chatting import ChatDecision
    from src.schemas.orchestrator import OrchestratorDecision
    for module, builder, names, schema in [
        (analysis,analysis.analysis_agent,{t.name for t in analysis.ANALYSIS_TOOLS},SpecialistReport),
        (email,email.email_agent,{'draft_email', 'send_email'},SpecialistReport),
        (chatting,chatting.chat_agent,set(),ChatDecision),
        (orchestrator,orchestrator.orchestrator_agent,set(),OrchestratorDecision),
    ]:
        monkeypatch.setattr(module,'create_agent',lambda **kwargs: kwargs)
        if module is analysis:
            continue  # Analysis now builds a two-step graph, tested through workflow tests.
        config=builder(object())
        assert {t.name for t in config['tools']}==names
        if module in (orchestrator, chatting):
            assert config['response_format'] is schema
        else:
            assert 'response_format' not in config
    assert 'execute_proposal' in {t.name for t in analysis.ANALYSIS_TOOLS}
    assert 'send_email' not in {t.name for t in analysis.ANALYSIS_TOOLS}


def test_respond_schema_cannot_delegate():
    assert set(ChatReply.model_json_schema()["properties"]) == {"reply"}
    with pytest.raises(ValidationError):
        ChatReply(reply=None, needs_work=True, task=TASK)
