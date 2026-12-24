# Co z nabídek Calcu jde a čím

LibreOffice 26.8. [English](coverage.md) „Ne“ znamená schválně nebo zatím ne, důvod je vedle.

| Nabídka | Co | Čím |
|---|---|---|
| Soubor | nový, otevřít (`.ods .ots .fods .xlsx .xlsm .xls .csv .tsv`), uložit jako a kopie (`.ods .xlsx`), export PDF a CSV | `calc_file` |
| | nastavení stránky: orientace, na kolik stránek, záhlaví a zápatí, okraje, oblast tisku, opakované řádky | `calc_format` s `page`; Zpět ho nevrátí |
| | uložit přes originál | `calc_destructive` |
| | tisk, digitální podpis, odeslání e-mailem, vlastnosti, šablony, průvodci | ne: patří uživateli |
| Úpravy | zpět | `calc_undo` (jen Claudovy kroky) |
| | znovu, schránka | ne: schránka a kroky jsou uživatele; kopírování a přesun umí `calc_structure` |
| | hledat a nahradit | `calc_find`; `calc_write` s `replace` |
| | sledování změn LibreOffice | ne: místo něj `calc_history` |
| | odkazy na jiné soubory | ne: bezpečnost; vzorec s odkazem jen s `allow_external` |
| Zobrazit | ukotvit řádky a sloupce | `calc_format` |
| | posun na oblast | `calc_show`, jen na přání |
| | lišty, lupa, celá obrazovka, rozdělení okna | ne: vzhled okna patří uživateli |
| Vložit | graf, kontingenční tabulka, obrázek, tvar, textové pole, poznámka | `calc_object` |
| | malý obrázek v buňce, po najetí myší velký | `calc_object`, `image` s volbou `popup`; přežije jen v `.ods` |
| | zaškrtávátko, seznam, číselník | `calc_object`; tlačítko ne, spouští makro |
| | pojmenovaná oblast | `calc_structure` |
| | funkce, datum, odkaz (`HYPERLINK`) | `calc_write` |
| | minigrafy | zrušit a seskupit `calc_command`; vytvořit ne, jde jen přes dialog |
| | zvuk a video, OLE objekt, fontwork, podpis | ne |
| Formát | písmo, barvy, ohraničení, číselné formáty, zarovnání, styly, sloučení, šířky, podmíněné formátování | `calc_format` |
| | velikost písmen, odsazení, zalomení stránky | `calc_command` |
| | styl stránky, vlastní styl buňky | `calc_uno` |
| | barevná škála, datové pruhy | `calc_format`, `conditional` se `scale` nebo `bars` |
| | sady ikon | ne: LibreOffice při jejich vytvoření přes API padá |
| List | vložit, přejmenovat, kopírovat, přesunout, skrýt, řádky a sloupce | `calc_structure` |
| | smazat list | `calc_destructive` |
| | vložit nebo smazat buňky s posunem | `calc_command` (`InsertCellsDown`, `DeleteCell`) |
| | barva karty, vyplnění řady | `calc_command` |
| | odkaz na list v jiném souboru | ne: bezpečnost |
| Data | řazení, filtr, seskupení, tabulka | `calc_structure` |
| | automatický filtr | `calc_command` (`DataFilterAutoFilter`) |
| | ověření vstupu | `calc_format` |
| | kontingenční tabulka | `calc_object` |
| | mezisoučty, konsolidace, scénáře | `calc_uno` nebo vzorce; nezkoušeno |
| | hledání řešení | `calc_goal_seek` |
| | řešitel, statistika | ne: jen přes dialog, řešitel při pokusu shodil LibreOffice |
| | text do sloupců | `calc_read` + `calc_write` |
| | externí data, databáze, XML zdroj | ne: bezpečnost |
| Nástroje | detektiv (předchůdci, následníci, chyby) | `calc_command` |
| | přepočet | `calc_command` (`Calculate`, `CalculateHard`) |
| | uzamknout list | ne: nastavuje uživatel; zámek respektujeme |
| | pravopis, automatické opravy, nastavení, rozšíření | ne: patří uživateli |
| | makra v sešitu (Basic, Python), Basic v LibreOffice | `calc_macro`, spuštění `calc_run_macro`; výchozí stav vypnuto, každé spuštění potvrzuje uživatel (jde vypnout `makra_bez_dotazu`) |

## Příkazy z nabídek

`calc_command` pracuje ze schváleného seznamu v `commands.py`, ne ze seznamu zákazů. Hledání (`search`) ukáže i nepovolené
příkazy a řekne, který nástroj je nahrazuje. Všechny povolené jsme projeli na sloučených buňkách a maticových vzorcích:
co umělo otevřít hlášku čekající na kliknutí, je buď vyřazené, nebo se odmítne předem.
