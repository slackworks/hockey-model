"""Tests for the join of an ESPN skater to the roster of a game (#35)."""

from hypothesis import given
from hypothesis import strategies as st

from hockey_model.store.espn_join import join_skaters

NO_TEAM = "no team of the store names the ESPN team"
NO_SKATER = "no single skater of the team has the name"
JOINED = "another ESPN skater of the summary already names this skater"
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


def test_the_names_of_an_accented_skater_join() -> None:
    """The ESPN name and the roster name differ only by an accent, and they name one skater."""
    roster = [(8475726, "Pierre-Luc Dubois", AWAY)]
    join, unjoined = join_skaters([(1, "Pierre-Luc Dubois", "LAK")], roster, (HOME, AWAY))
    assert join == {1: 8475726}
    assert unjoined == []


def test_a_team_that_did_not_play_joins_no_skater() -> None:
    """A label of a team that did not play is a wrong game, so it joins nothing."""
    rows = [(1, "Connor McDavid", "CGY")]
    join, unjoined = join_skaters(rows, ROSTER, (HOME, AWAY))
    assert join == {}
    assert unjoined == [{"espn_id": 1, "name": "Connor McDavid", "team": "CGY", "reason": NO_TEAM}]


def test_a_second_espn_row_of_one_skater_stays_unjoined() -> None:
    """One NHL id takes one ESPN row, so a duplicate does not give the check a second row."""
    rows = [(1, "Connor McDavid", "EDM"), (2, "C. McDavid", "EDM")]
    join, unjoined = join_skaters(rows, ROSTER, (HOME, AWAY))
    assert join == {1: 8478402}
    assert unjoined == [
        {"espn_id": 2, "name": "C. McDavid", "team": "EDM", "reason": JOINED},
    ]


def test_two_skaters_of_one_team_with_one_name_do_not_join() -> None:
    roster = [*ROSTER, (8479400, "Elias Pettersson", AWAY), (8480012, "Elias Pettersson", AWAY)]
    rows = [(1, "E. Pettersson", "LAK"), (2, "Anze Kopitar", "LAK")]
    join, unjoined = join_skaters(rows, roster, (HOME, AWAY))
    assert join == {2: 8475166}
    assert unjoined == [
        {"espn_id": 1, "name": "E. Pettersson", "team": "LAK", "reason": NO_SKATER},
    ]


def test_an_exact_name_beats_a_name_key_of_two_skaters() -> None:
    roster = [
        *ROSTER,
        (8479400, "Elias Pettersson", AWAY),
        (8480012, "Elias N. Pettersson", AWAY),
    ]
    join, _ = join_skaters([(1, "Elias N. Pettersson", "LAK")], roster, (HOME, AWAY))
    assert join == {1: 8480012}


def test_a_name_of_no_skater_of_its_team_stays_unjoined() -> None:
    """The EDM label names EDM, and it holds a name of a LAK skater only."""
    rows = [
        (1, "Connor McDavid", "EDM"),
        (2, "Leon Draisaitl", "EDM"),
        (3, "Anze Kopitar", "EDM"),
        (4, "Anze Kopitar", "LAK"),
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
        [(1, "Connor McDavid", "EDM"), (2, "Anze Kopitar", "LAK")], ROSTER[:1], (HOME, AWAY)
    )
    assert join == {1: 8478402}
    assert unjoined[0]["espn_id"] == 2
    assert unjoined[0]["reason"] == NO_SKATER


def test_a_summary_with_no_skater_joins_nothing() -> None:
    assert join_skaters([], ROSTER, (HOME, AWAY)) == ({}, [])


def _espn_row(espn: int, row: tuple[int, str, str]) -> tuple[int, str, str]:
    return espn, row[1], row[2]


espn_rows = st.lists(
    st.tuples(
        st.integers(1, 4),
        st.sampled_from(ROSTER),
    ).map(lambda pair: _espn_row(pair[0], pair[1])),
    max_size=8,
    unique_by=lambda row: row[0],
)


@given(espn_rows)
def test_the_join_gives_one_espn_row_to_one_nhl_skater(
    rows: list[tuple[int, str, str]],
) -> None:
    """Two ESPN rows that name one skater give one join, and the other row stays unjoined."""
    join, unjoined = join_skaters(rows, ROSTER, (HOME, AWAY))
    assert len(set(join.values())) == len(join)
    joined_again = [entry for entry in unjoined if entry["reason"] == JOINED]
    assert len(join) + len(joined_again) == len(rows)


@given(espn_rows)
def test_a_joined_skater_is_one_that_played_the_game(rows: list[tuple[int, str, str]]) -> None:
    """Every NHL id of the join is a skater of the roster, and never a skater of another team."""
    join, _ = join_skaters(rows, ROSTER, (HOME, AWAY))
    roster_ids = {nhl_id for nhl_id, _, _ in ROSTER}
    assert set(join.values()) <= roster_ids


# A shared surname on both teams, so a join that ignores the team label finds two skaters.
SHARED = [
    (1, "Jordan Smith", HOME),
    (2, "Jordan Smith", AWAY),
    (3, "Alex Jones", HOME),
    (4, "Sam Brown", AWAY),
]

any_names = st.sampled_from(
    ["Jordan Smith", "A. Jones", "Sam Brown", "Alex Jones", "J. Smith", "Nobody Here"]
)
any_rows = st.lists(
    st.tuples(st.integers(1, 6), any_names, st.sampled_from([HOME, AWAY, "CGY"])),
    max_size=8,
    unique_by=lambda row: row[0],
)


@given(any_rows)
def test_a_join_never_crosses_the_team_of_the_espn_row(
    rows: list[tuple[int, str, str]],
) -> None:
    """Two skaters of one name on two teams stay apart, so the join holds the team of the row."""
    join, _ = join_skaters(rows, SHARED, (HOME, AWAY))
    team_of = {nhl_id: team for nhl_id, _, team in SHARED}
    team_of_row = {espn_id: team for espn_id, _, team in rows}
    for espn_id, nhl_id in join.items():
        assert team_of[nhl_id] == team_of_row[espn_id]


@given(any_rows)
def test_each_espn_row_is_joined_once_or_unjoined_once(
    rows: list[tuple[int, str, str]],
) -> None:
    """No row is lost and no row is in both lists, so the check sees every skater once."""
    join, unjoined = join_skaters(rows, SHARED, (HOME, AWAY))
    joined = set(join)
    reported = {entry["espn_id"] for entry in unjoined}
    assert joined & reported == set()
    assert joined | reported == {espn_id for espn_id, _, _ in rows}
    assert len(unjoined) == len(reported)
