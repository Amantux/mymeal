// The recipe editor's own row helpers, for test_editor_round_trip.py: what the
// editor would send for typed rows, or for rows it has just loaded.
//   node editor.mjs < {"typed": [row, ...]} | {"loaded": [ingredient, ...]}
import { readFileSync } from 'node:fs'
import { ingredientToRow, rowToPayload } from '../../../frontend/src/utils/ingredientEdit.js'

const { typed, loaded, edit } = JSON.parse(readFileSync(0, 'utf8'))
const rows = typed || loaded.map(ingredientToRow).map((r) => ({ ...r, ...edit }))
process.stdout.write(JSON.stringify({ rows, payload: rows.map(rowToPayload) }))
