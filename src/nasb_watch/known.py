"""Real owners that share a name with an Egyptian brand, so their sites are skipped.

Every site here is listed in Wikidata as an official website (property P856), checked on
2026-12-23. A name that is missing here is not suspicious because of that: it only means that
nobody has checked it yet.
"""

from __future__ import annotations

_GROUPS: dict[str, str] = {
    "Vodafone companies in other countries": """
        vodafone.com vodafone.al vodafone.cm vodafone.co.uk vodafone.com.au vodafone.com.tr
        vodafone.cz vodafone.de vodafone.es vodafone.gr vodafone.hu vodafone.ie vodafone.in
        vodafone.is vodafone.it vodafone.nl vodafone.om vodafone.pt vodafone.qa vodafone.ro
        vodafone.ua vodafoneziggo.nl vodafonethree.com vodafonefoundation.com
        airtel-vodafone.com""",
    "e& and Etisalat companies": "eand.com etisalat.com.eg etisalat.com.ng etisalat.lk",
    "Orange companies in other countries": """
        orange.com orange.be orange.bf orange.cd orange.ci orange.cm orange.es orange.fr
        orange.jo orange.lu orange.ma orange.md orange.mg orange.pl orange.ro orange.sk
        orange.sl orange.sn orange.tn orangearmenia.am orangerca.com orange-bissau.com
        orange-business.com orange-store.com orange-studio.fr orangebank.es orangebank.fr
        orangecyberdefense.com orangemoney.eu orangemoney.fr""",
    "QNB companies in other countries": "qnb.co.id qnb.com.tn qnb.com.tr qnbbank.com",
    "CIB Bank in Hungary, Industrial Bank in China": "cib.hu cib.com.cn",
    "National Bank of Ethiopia": "nbe.gov.et",
    "Business Development Bank of Canada": "bdc.ca",
    "College of Business Education, Tanzania": "cbe.ac.tz",
}

KNOWN: dict[str, str] = {site: owner for owner, sites in _GROUPS.items() for site in sites.split()}

# Only Egyptian government bodies can register a name under gov.eg.
_GOVERNMENT = ".gov.eg"


def known_owner(site: str) -> str | None:
    if site.endswith(_GOVERNMENT):
        return "Egyptian government"
    return KNOWN.get(site)
