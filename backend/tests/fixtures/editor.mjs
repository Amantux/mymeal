// The recipe editor's own row helpers, for test_editor_round_trip.py and
// test_editor_grid.py: the rows a screen would show, and what it would send.
//
//   {"from": "loaded" | "parsed" | "reviewed" | "typed", "rows": [...],
//    "proposals": [...], "edit": {field: value}, "reads": {key: parsed}}
//
// "edit" may also hold "text", another line for a row kept as written, and
// "out", the fields taken out beside it.
//
// There is no server here, so a line that /recipes/parse has to read is asked
// for: the answer is then {"unread": {key: {line, was}}}, and the caller asks
// again with those in "reads".
import { readFileSync } from 'node:fs'
import {
  UNIT_SPELLINGS, ingredientToRow, isFilled, parsedRows, readRows, rowToPayload, settleRows, tidiedRow,
} from '../../../frontend/src/utils/ingredientEdit.js'

const given = JSON.parse(readFileSync(0, 'utf8'))
const unread = {}
const parse = async (lines, was) => lines.map((line, i) => {
  const key = JSON.stringify([line, was?.[i]])
  if (!given.reads?.[key]) unread[key] = { line, was: was?.[i] }
  return given.reads?.[key] || { display: line }
})

const opened = {
  typed: async (rows) => rows,
  loaded: (rows) => readRows(rows, parse),                 // a recipe, a version
  parsed: async (rows) => parsedRows(rows),                // a paste, a draft
  tidied: async (rows) => (await readRows(rows, parse)).map(
    (r, i) => tidiedRow(r, given.proposals[i])),
  reviewed: async (rows) => rows.map(                      // an import's review
    (r, i) => tidiedRow(ingredientToRow(r), given.proposals[i])),
}[given.from]

const shown = given.spellings ? [] : await opened(given.rows)
// What IngredientRows does with a row: copies it, whole. A row kept as written
// has one box, so an edit of any other is not possible there.
const edited = shown.map((r) => {
  const row = JSON.parse(JSON.stringify(r))
  for (const [field, value] of Object.entries(given.edit || {})) {
    if (field === 'text') { if (row.asWritten) row.display = value }
    else if (field === 'line') { if (row.asWritten || row.freeText) row.display += value }
    else if (field === 'section' || field === 'out' || !(row.asWritten || row.freeText)) row[field] = value
  }
  return row
})
const kept = given.spellings ? [] : await settleRows(edited.filter(isFilled), parse)
process.stdout.write(JSON.stringify(given.spellings ? UNIT_SPELLINGS
  : Object.keys(unread).length ? { unread }
    : { rows: shown, payload: kept.map(rowToPayload) }))
