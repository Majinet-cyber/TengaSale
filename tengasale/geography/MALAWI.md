# Malawi address directory

The website and application form read the same local snapshot from
[malawi_v1.json](malawi_v1.json). No geocoder, GPS permission or third-party
request is needed. The directory contains 28 districts and four cities.
The 301 traditional and sub-traditional authority names go into the
authority table. The other 138 choices include urban areas, wards and towns.
City areas such as Lilongwe Area 25 are available in the picker separately.

The release runs `python manage.py seed_malawi_locations` after migrations.
The command adds missing reference rows in a transaction. It preserves
older entries and existing applications. The default import normalises legacy region suffixes, Mzuzu and Nkhatabay in place when the corresponding canonical record is absent. Use `--dry-run` for coverage without database writes. Historical spellings are accepted
on the original application within the original district. To update the list,
compare names by parent, keep stable codes, document the source, update
the coverage tests and run the command twice on a test database.

## Sources and changes

Adapted from Open Admin Data's [Malawi districts](https://openadmindata.org/mw/districts/)
and [TA and area directory](https://openadmindata.org/mw/tas/), consulted
12 December 2026, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
The local keys omit the MW prefix. We excluded lakes, parks and reserves,
separated urban localities, normalised labels and added local extension keys
for new entries. Local extension keys are internal identifiers. The snapshot
can lag gazetted changes.

Published reports used for additions and classification changes include

- [Chitipa, Malawi News Agency](https://www.manaonline.gov.mw/index.php?Itemid=365&id=711%3Amanaonline&limitstart=190&option=com_k2&task=user&view=itemlist) for Lwangwa and six sub-authorities.
- [Rumphi, Malawi News Agency](https://www.manaonline.gov.mw/index.php?id=713%3Ad41d8cd98f00b204e9800998ecf8427e&limitstart=4250&option=com_k2&start=2990&task=user&view=itemlist) for Chapinduka, Chipofya, Chimphamba and Chiwiriwiri.
- [Ntchisi, Malawi News Agency](https://www.manaonline.gov.mw/index.php?Itemid=412&id=8963%3Agovernment-elevates-5-chiefs-in-ntchisi&option=com_k2&view=item) for Sambakunsi, Mikwala, Nkhondo, Mndinda and Lombwa.
- [Lilongwe, Malawi News Agency](https://www.manaonline.gov.mw/index.php?Itemid=412&id=1259%3Agovernment-to-support-development-cautious-chiefs&option=com_k2&view=item) for Msinde, Chiwaula and Malembo and [a second report](https://www.manaonline.gov.mw/index.php?Itemid=412&id=8289%3Apromote-peace-unity-chiefs-told&option=com_k2&view=item) for Namaguya and Zakaliya.
- [Zomba, Atlas Malawi](https://atlasmalawi.com/government-elevates-7-chiefs-in-zomba-district/) for Nkapita, Namadidi, Lamusi and Kamwendo.

## Coverage by district and city

| Region | District or city | TA | STA | Other areas |
|---|---|---:|---:|---:|
| Northern | Chitipa | 6 | 9 | 1 |
| Northern | Karonga | 5 | 0 | 1 |
| Northern | Nkhata Bay | 11 | 2 | 1 |
| Northern | Rumphi | 7 | 7 | 1 |
| Northern | Mzimba | 10 | 1 | 1 |
| Northern | Likoma | 1 | 0 | 1 |
| Northern | Mzuzu City | 0 | 0 | 15 |
| Central | Kasungu | 15 | 11 | 1 |
| Central | Nkhotakota | 6 | 1 | 1 |
| Central | Ntchisi | 8 | 4 | 1 |
| Central | Dowa | 7 | 0 | 2 |
| Central | Salima | 10 | 0 | 2 |
| Central | Lilongwe | 18 | 5 | 0 |
| Central | Mchinji | 9 | 4 | 1 |
| Central | Dedza | 8 | 0 | 1 |
| Central | Ntcheu | 9 | 2 | 1 |
| Central | Lilongwe City | 0 | 0 | 58 |
| Southern | Mangochi | 10 | 3 | 2 |
| Southern | Machinga | 13 | 3 | 2 |
| Southern | Zomba | 10 | 4 | 0 |
| Southern | Chiradzulu | 6 | 3 | 1 |
| Southern | Blantyre | 8 | 0 | 0 |
| Southern | Mwanza | 2 | 1 | 1 |
| Southern | Thyolo | 11 | 3 | 2 |
| Southern | Mulanje | 6 | 2 | 1 |
| Southern | Phalombe | 6 | 0 | 1 |
| Southern | Chikwawa | 9 | 2 | 2 |
| Southern | Nsanje | 9 | 0 | 1 |
| Southern | Balaka | 6 | 4 | 2 |
| Southern | Neno | 4 | 0 | 1 |
| Southern | Zomba City | 0 | 0 | 10 |
| Southern | Blantyre City | 0 | 0 | 23 |
