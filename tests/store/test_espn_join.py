"""Tests for the join of an ESPN skater to the roster of a game (#35)."""

from hockey_model.store.espn_join import join_skaters

NO_TEAM = "no team of the store names the ESPN team"
NO_SKATER = "no single skater of the team has the name"
HOME = "EDM"
AWAY = "LAK"

ROSTER = [
    (8478402, "Connor McDavid", HOME),
    (8475166, "Anze Kopitar", AWAY),
    (8474564, "Drew Doughty", AWAY),
]


def test_a_full_name_that_one_skater_of_the_team_has_joins() -> None:
    join, unjoined = join_skaters([(1, "Connor McDavid", "EDM")], ROSTER, (HOME, AWAY))
    assert join == {1: 8478402}
    assert unjoined == []


def test_an_initial_and_a_surname_join_a_full_name() -> None:
    join, unjoined = join_skaters([(1, "C. McDavid", "EDM")], ROSTER, (HOME, AWAY))
    assert join == {1: 8478402}
    assert unjoined == []


def test_a_team_label_that_is_not_an_nhl_code_is_inferred_from_the_names() -> None:
    """ESPN labels this team LA, and the store names it LAK."""
    rows = [(1, "Anze Kopitar", "LA"), (2, "Drew Doughty", "LA")]
    join, unjoined = join_skaters(rows, ROSTER, (HOME, AWAY))
    assert join == {1: 8475166, 2: 8474564}
    assert unjoined == []


def test_a_label_that_no_roster_name_matches_joins_no_skater() -> None:
    """A label with no vote has no team of the store, so its skaters stay unjoined."""
    rows = [(1, "Ghost Player", "XXX"), (2, "Connor McDavid", "EDM")]
    join, unjoined = join_skaters(rows, ROSTER, (HOME, AWAY))
    assert join == {2: 8478402}
    assert unjoined == [{"espn_id": 1, "name": "Ghost Player", "team": "XXX", "reason": NO_TEAM}]


def test_a_label_whose_best_team_ties_with_a_second_team_names_neither() -> None:
    """A wrong team gives a wrong check with no error, so a tie joins nothing."""
    roster = [(1, "Same Name", HOME), (2, "Same Name", AWAY)]
    rows = [(3, "Same Name", "XXX")]
    join, unjoined = join_skaters(rows, roster, (HOME, AWAY))
    assert join == {}
    assert unjoined[0]["reason"] == NO_TEAM


def test_two_skaters_of_one_team_with_one_name_do_not_join() -> None:
    roster = [*ROSTER, (8479400, "Elias Pettersson", AWAY), (8480012, "Elias Pettersson", AWAY)]
    rows = [(1, "E. Pettersson", "LA"), (2, "Anze Kopitar", "LA")]
    join, unjoined = join_skaters(rows, roster, (HOME, AWAY))
    assert join == {2: 8475166}
    assert unjoined == [{"espn_id": 1, "name": "E. Pettersson", "team": "LA", "reason": NO_SKATER}]


def test_an_exact_name_beats_a_name_key_of_two_skaters() -> None:
    roster = [
        *ROSTER,
        (8479400, "Elias Pettersson", AWAY),
        (8480012, "Elias N. Pettersson", AWAY),
    ]
    join, _ = join_skaters([(1, "Elias N. Pettersson", "LA")], roster, (HOME, AWAY))
    assert join == {1: 8480012}


def test_a_name_of_no_skater_of_its_team_stays_unjoined() -> None:
    """The EDM label names EDM, and it holds a name of a LAK skater only."""
    rows = [
        (1, "Connor McDavid", "EDM"),
        (2, "Leon Draisaitl", "EDM"),
        (3, "Anze Kopitar", "EDM"),
        (4, "Anze Kopitar", "LA"),
    ]
    roster = [*ROSTER, (8477934, "Leon Draisaitl", HOME)]
    join, unjoined = join_skaters(rows, roster, (HOME, AWAY))
    assert join == {1: 8478402, 2: 8477934, 4: 8475166}
    assert unjoined == [{"espn_id": 3, "name": "Anze Kopitar", "team": "EDM", "reason": NO_SKATER}]


def test_a_name_that_is_empty_joins_nothing() -> None:
    rows = [(1, "", "EDM"), (2, "Connor McDavid", "EDM")]
    join, unjoined = join_skaters(rows, ROSTER, (HOME, AWAY))
    assert join == {2: 8478402}
    assert unjoined == [{"espn_id": 1, "name": "", "team": "EDM", "reason": NO_SKATER}]


def test_a_roster_of_one_team_joins_only_its_own_skaters() -> None:
    join, unjoined = join_skaters(
        [(1, "Connor McDavid", "EDM"), (2, "Anze Kopitar", "LA")], ROSTER[:1], (HOME, AWAY)
    )
    assert join == {1: 8478402}
    assert unjoined[0]["espn_id"] == 2
    assert unjoined[0]["reason"] == NO_TEAM


def test_a_summary_with_no_skater_joins_nothing() -> None:
    assert join_skaters([], ROSTER, (HOME, AWAY)) == ({}, [])
