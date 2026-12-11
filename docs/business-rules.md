# Business rules without transactions

Roadmap 2.4 gate, Work Item WI-2026-12-11-001. Tested against rqlite v10.7.4 in `ci/rules/` by the OneDev job `rules`: 30 clients write at the same moment through the three nodes of a real cluster. The tests are not product code.

Every rule is a constraint of the table, so breaking it is an error. All the statements of one operation go in one request with `?transaction`, and rqlite undoes the whole request on an error.

| Rule | How | Tests |
| --- | --- | --- |
| Reserve if free | `CHECK (stock >= 0)`; the reservation subtracts from the stock | `last_unit`, `sale_without_all_the_items` |
| Next readable code | `INSERT` of the highest code of that type plus one, with a unique constraint | `order_codes`, `each_type_has_its_own_codes` |
| Next fiscal number | `INSERT` of the highest number of that series plus one, with a unique constraint | `fiscal_numbers`, `each_series_has_its_own_numbers` |
| Unique CPF/CNPJ | Unique constraint; a missing document is `NULL`, which never repeats | `same_document`, `no_document` |
| No write takes effect twice | The technical key is the primary key of the operation's first `INSERT`, so sending it again is an error that undoes the rest | `same_write_again`, `the_leader_dies` |

With the Leader killed during 200 sales, the clients sent the writes without an answer again, with the same technical keys: exactly 200 units were sold, with the numbers 1 to 200. As a control, `read_then_write_would_sell_twice` confirms that the same clients do sell one unit twice when they read the stock before writing.

## Limits

- A statement that changes no row is not an error: a reservation of an item that does not exist would pass without reserving anything. Each rule must be written so that breaking it violates a constraint.

## Gate result

Every rule fits an atomic batch of conditional statements, so RFC-0001 C-CONDITIONAL-WRITES stands.
