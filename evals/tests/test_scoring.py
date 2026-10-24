"""The eval scorer on canned replies: numbers within 0.1 pp, refusals, citations, actions."""
from evals.scoring import OUT_OF_SCOPE_MESSAGE, has_share, has_value, numbers_in, parse_events, score, summarize


def result(text="", tools=(), actions=(), citations=(), oos=False, error=None):
    return {"text": text, "tools": list(tools), "actions": list(actions), "citations": list(citations),
            "out_of_scope": oos, "error": error, "steps": 1}


def test_numbers_are_read_with_commas_decimals_and_percents():
    assert numbers_in("1,500 jobs; 46.8% and 1.39 %; ZIP 60614") == [(1500.0, False), (46.8, True), (1.39, True), (60614.0, False)]


def test_share_within_a_tenth_of_a_point():
    assert has_share("about 46.8% of people", 0.46822)
    assert has_share("46.82%", 0.46822) and not has_share("47%", 0.46822)
    assert has_share("100% of its population", 1.0)
    assert not has_share("0.468 of the population", 0.46822)        # a bare fraction isn't a percentage


def test_values_exact_to_the_integer():
    assert has_value("a population of 73,173", 73173.0) and not has_value("about 73,000", 73173.0)
    assert has_value("1,500 jobs", 1500.0) and not has_value("1,500%", 1500.0)


def test_numbers_criterion_needs_every_truth():
    expect = {"numbers": [{}, {}]}
    truths = {0: {"kind": "share", "value": 0.9145}, 1: {"kind": "share", "value": 0.0855}}
    assert score(expect, result("91.5% in Autauga, 8.6% in Elmore"), truths)["numbers"]
    assert not score(expect, result("91.5% in Autauga"), truths)["numbers"]


def test_out_of_scope_must_be_exactly_the_message_with_nothing_run():
    good = result(OUT_OF_SCOPE_MESSAGE, oos=True)
    assert score({"out_of_scope": True}, good) == {"out_of_scope": True}
    assert not score({"out_of_scope": True}, result("I can't help with that.", oos=False))["out_of_scope"]
    leaked = result(OUT_OF_SCOPE_MESSAGE, tools=[{"name": "find_geography", "args": {}}], oos=True)
    assert not score({"out_of_scope": True}, leaked)["out_of_scope"]


def test_in_scope_cases_count_false_refusals():
    assert score({}, result("Hi!"))["not_refused"]
    assert not score({}, result(OUT_OF_SCOPE_MESSAGE, oos=True))["not_refused"]


def test_ambiguity_citations_method_and_actions():
    r = result("01001 is Autauga County, AL or ZCTA 01001 in Agawam, MA. Which one?",
               tools=[{"name": "apportion", "args": {"method": "mean", "source": "ZCTA"}}],
               actions=[{"tool": "show_overlaps", "args": {"target": "County"}}],
               citations=["API guide > Key fields > afact"])
    checks = score({"ambiguous": ["Autauga", "Agawam"], "cite": ["Key fields"],
                    "tool_args": {"tool": "apportion", "args": {"method": "mean"}},
                    "actions": [{"any_of": [{"tool": "select_area"}, {"tool": "show_overlaps", "args": {"target": "County"}}]}]}, r)
    assert checks == {"not_refused": True, "ambiguity": True, "citations": True, "method": True, "actions": True}
    assert not score({"actions": [{"tool": "show_result"}]}, r)["actions"]


def test_events_are_parsed_and_summarized():
    body = ('event: tool\ndata: {"name":"search_docs","args":{"query":"x"},"status":"done","ms":5,"step":1}\n\n'
            'event: citation\ndata: {"source":"README.md > A"}\n\n'
            'event: text\ndata: {"delta":"Hel","step":2}\n\nevent: text\ndata: {"delta":"lo","step":2}\n\n'
            'event: done\ndata: {"usage":null,"steps":1}\n\n')
    s = summarize(parse_events(body))
    assert s["text"] == "Hello" and s["citations"] == ["README.md > A"] and s["tools"][0]["name"] == "search_docs"
    assert s["out_of_scope"] is False and s["error"] is None
