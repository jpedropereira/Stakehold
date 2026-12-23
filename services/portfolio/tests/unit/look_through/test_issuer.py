"""issuer_key: the single-name overlap rule (risk spec §8, RK-22). The cases are IWDA's own."""

import pytest
from portfolio.look_through.issuer import issuer_key


def test_share_classes_of_one_company_share_a_key():
    assert issuer_key("ALPHABET CLASS A", "United States") == issuer_key(
        "ALPHABET CLASS C", "United States"
    )


def test_the_key_is_the_name_without_its_share_class_and_the_location():
    assert issuer_key("BERKSHIRE HATHAWAY INC CLASS B", "United States") == (
        "BERKSHIRE HATHAWAY",
        "United States",
    )


def test_two_lines_with_one_name_in_one_country_merge():
    # Lindt's registered and participation shares, both "CHOCOLADEFABRIKEN LINDT & SPRUENGL".
    name = "CHOCOLADEFABRIKEN LINDT & SPRUENGL"
    assert issuer_key(name, "Switzerland") == issuer_key(name, "Switzerland")


def test_one_name_in_two_countries_is_two_issuers():
    # EQT Corp (US) and EQT AB (Sweden).
    assert issuer_key("EQT", "United States") != issuer_key("EQT", "Sweden")


@pytest.mark.parametrize(
    "name, expected",
    [
        ("SHOPIFY SUBORDINATE VOTING CLASS A", "SHOPIFY"),
        ("ALPHABET CLASS A", "ALPHABET"),
        ("Meta Platforms  Class A", "META PLATFORMS"),
        ("ROGERS COMMUNICATIONS NON-VOTING CLASS B", "ROGERS COMMUNICATIONS"),
        ("HENKEL PREF", "HENKEL"),
        ("SCHINDLER HOLDING PARTICIPATION CERTIFICATE", "SCHINDLER HOLDING"),
        ("CLASS ACTION CORP", "CLASS ACTION"),  # only a trailing class (or legal form) goes
    ],
)
def test_share_class_suffixes_are_stripped(name, expected):
    assert issuer_key(name, "X")[0] == expected


def test_a_line_with_no_name_has_no_key():
    assert issuer_key(None, "United States") is None
    assert issuer_key("  ", "United States") is None


# Cross-provider: iShares (IWDA) and Vanguard (VWCE) spell the same issuer differently. Each pair
# is the two providers' real spellings of one company.
@pytest.mark.parametrize(
    "ishares, vanguard, location",
    [
        ("APPLE", "Apple Inc", "United States"),
        ("NVIDIA", "NVIDIA Corp", "United States"),
        ("META PLATFORMS INC CLASS A", "Meta Platforms Inc", "United States"),
        ("ELI LILLY", "Eli Lilly & Co", "United States"),
        ("PROCTER & GAMBLE", "Procter & Gamble Co/The", "United States"),
        ("KKR AND CO INC", "KKR & Co Inc", "United States"),
        ("LOWES COMPANIES INC", "Lowe's Cos Inc", "United States"),
        ("SHELL PLC", "Shell PLC", "United Kingdom"),
        ("TOYOTA MOTOR CORP", "Toyota Motor Corp", "Japan"),
        ("ASML HOLDING NV", "ASML Holding NV", "Netherlands"),
        ("NOVO NORDISK CLASS B", "Novo Nordisk A/S", "Denmark"),
        ("SIEMENS N AG", "Siemens AG", "Germany"),
        ("NESTLE SA", "Nestle SA", "Switzerland"),
    ],
)
def test_the_same_issuer_has_one_key_across_providers(ishares, vanguard, location):
    assert issuer_key(ishares, location) == issuer_key(vanguard, location)


@pytest.mark.parametrize(
    "a, b",
    [
        # A REIT is often a separate issuer from the company it is named after, so "REIT" is
        # never stripped, though iShares appends it to names Vanguard writes without it.
        ("Sekisui House Ltd", "Sekisui House Reit Inc"),
        ("Keppel Ltd", "Keppel REIT"),
        # Only trailing legal forms go: a different company that differs before them stays apart.
        ("Siemens AG", "Siemens Energy AG"),
    ],
)
def test_different_issuers_keep_different_keys(a, b):
    assert issuer_key(a, "X") != issuer_key(b, "X")


@pytest.mark.parametrize(
    "name, expected",
    [
        ("Toronto-Dominion Bank/The", "TORONTO DOMINION BANK"),
        ("L'Oreal SA", "LOREAL"),
        ("SAMSUNG ELECTRONICS-PREF", "SAMSUNG ELECTRONICS"),
        ("CLASS ACTION CORP", "CLASS ACTION"),
        # The key is also the label the names view shows, so a dot inside a name splits it
        # rather than fusing it ("AMAZONCOM"), while the dots of initials still go.
        ("Amazon.com Inc", "AMAZON COM"),
        ("AMAZON.COM INC", "AMAZON COM"),
        ("Grupo Bimbo S.A.B. de C.V.", "GRUPO BIMBO SAB DE CV"),
        ("Heineken N.V.", "HEINEKEN"),
        ("U.S. Bancorp", "US BANCORP"),
        ("Hyundai Motor Co.,Ltd", "HYUNDAI MOTOR"),
    ],
)
def test_legal_forms_and_punctuation_are_normalised(name, expected):
    assert issuer_key(name, "X")[0] == expected
