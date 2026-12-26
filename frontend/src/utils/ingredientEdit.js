// Pure transforms between the API's serialized ingredients and the structured
// editor rows in RecipeDetail. They live here, not in the view, because this
// is the round-trip that silently destroys data when a field is missed: the
// editor rebuilds every ingredient from these rows on save, so any serialized
// field that ingredientToRow doesn't carry (and rowToPayload doesn't send
// back) is WIPED the first time someone opens edit and saves — even if they
// never touched that ingredient. It happened to `qualifier` (caught before
// anything wrote it) and it shipped for `section`: imported recipes carried
// "For the drizzle" groupings that evaporated on the first unrelated edit.
// Keeping the pair in one tested module is what stops the third occurrence.

// The line as it was loaded, for as long as nobody has edited the row. The
// fields hold less than the line can say ("2 dozen large eggs" is a 2 and an
// egg), so a line rebuilt from them on every save loses the rest of it.
const FIELDS = ['quantity', 'unit', 'food', 'note', 'qualifier', 'refRecipeId']
const fieldsOf = (r) => JSON.stringify(FIELDS.map((f) => String(r[f] ?? '').trim()))
export function withLine(row, line) {
  return line ? { ...row, loaded: { line, fields: fieldsOf(row) } } : row
}

// What the amount box should show: the stored number — or, when the line opens
// with an amount that is more than that number ("2 dozen", "2-3", "three"),
// those words. They are what was typed into the box, and editing another field
// must not turn them into the bare number.
function amountText(i, row) {
  // Everything behind the amount, the way compose() writes it. The catalog may
  // hold "egg" for the "eggs" of the line.
  const named = [row.unit, row.qualifier, row.food].map((w) => String(w || '').trim()).filter(Boolean)
  if (!named.length) return row.quantity
  const escape = (w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const note = row.note.trim() ? `(?:, ${escape(row.note.trim())})?` : ''
  const m = (i.display || '').trim().match(
    new RegExp(`^(.+?) ${named.map((w) => `${escape(w)}(?:e?s)?`).join(' ')}${note}$`, 'i'))
  if (!m) return row.quantity
  const number = amountOf(m[1])
  return number !== null && Math.abs(number - (Number(i.quantity) || 0)) < 0.01 ? row.quantity : m[1]
}

export function rowToDisplay(r) {
  if (!r.freeText && r.loaded && r.loaded.fields === fieldsOf(r)) return r.loaded.line
  return compose(r)
}

function compose(r) {
  // A free-text row IS its line — there is nothing to compose it from, and
  // composing would keep only the words that happen to have a field ("a good
  // knob of butter, for finishing" has no quantity, unit or food) and drop the
  // rest.
  if (r.freeText) return (r.display || '').trim()
  // The variety belongs in front of the food, the way a person writes it:
  // "2 tsp Vietnamese cinnamon", not "2 tsp cinnamon, Vietnamese".
  const food = [(r.qualifier || '').trim(), (r.food || '').trim()].filter(Boolean).join(' ')
  const parts = [String(r.quantity ?? '').trim(), (r.unit || '').trim(), food].filter(Boolean)
  let d = parts.join(' ')
  const note = (r.note || '').trim()
  if (note) d = d ? `${d}, ${note}` : note
  return d
}

// Turn a stored (serialized) ingredient into an editor row. Structured ones
// (with a food) round-trip exactly; legacy free-text lines drop their whole
// display into the food field so nothing is lost and the row can be
// restructured or AI-tidied.
export function ingredientToRow(i) {
  const carried = { note: i.note || '', qualifier: i.qualifier || '', section: i.section || '' }
  // A component link is still the more structured reading of a row, so it keeps
  // precedence; the two are mutually exclusive in the editor anyway (the
  // free-text toggle isn't offered on a component row).
  if (i.refRecipe) {
    return withLine({ quantity: i.quantity || '', unit: i.unit?.name || '', food: i.refRecipe.name,
                      ...carried, refRecipeId: i.refRecipe.id, refRecipeName: i.refRecipe.name }, i.display)
  }
  // Declared prose. Read from the serialized flag, NEVER from "has no food":
  // emptiness already means "an importer couldn't structure this line", and
  // RecipeDetail.startEdit deliberately re-parses those into tidy rows. Treating
  // the two the same would either end that re-parse or feed the author's own
  // prose back through the parser — which is the round-trip loss this lane
  // exists to stop.
  if (i.freeText) {
    return { quantity: '', unit: '', food: '', display: i.display || '',
             freeText: true, ...carried }
  }
  if (i.food) {
    const row = { quantity: i.quantity || '', unit: i.unit?.name || '', food: i.food.name, ...carried }
    return withLine({ ...row, quantity: amountText(i, row) }, i.display)
  }
  return { quantity: '', unit: '', food: i.display || '', freeText: false, ...carried }
}

const VULGAR = { '½': 1 / 2, '⅓': 1 / 3, '⅔': 2 / 3, '¼': 1 / 4, '¾': 3 / 4, '⅛': 1 / 8, '⅜': 3 / 8, '⅝': 5 / 8, '⅞': 7 / 8 }

// The number an amount box holds, or null when it holds something else ("2-3",
// "a few"). "1 1/2" and "1½" are numbers to a cook and NaN to Number().
export function amountOf(text) {
  const t = String(text ?? '').trim()
  if (/^(\d+\.?\d*|\.\d+)$/.test(t)) return Number(t)
  const m = t.match(/^(?:(\d+)(?:\s+|(?=[^\d/\s])))?(?:(\d+)\/(\d+)|([½⅓⅔¼¾⅛⅜⅝⅞]))$/)
  if (!m || Number(m[3]) === 0) return null
  return Number(m[1] || 0) + (m[4] ? VULGAR[m[4]] : Number(m[2]) / Number(m[3]))
}

// Turn an editor row back into the shape PUT /recipes/:id accepts. Every field
// the serializer emits and the API stores must appear here, or editing wipes it.
export function rowToPayload(r, position) {
  const freeText = !!r.freeText
  return {
    // An amount that is not a number goes as it was typed: the API reads what
    // number and unit it can from it, and the line keeps the rest. A 0 here said "no amount" for "1 1/2".
    display: rowToDisplay(r),
    quantity: freeText ? 0 : amountOf(r.quantity) ?? (String(r.quantity ?? '').trim() || 0),
    // Blanked for a free-text row rather than merely ignored server-side: a row
    // toggled INTO the lane still carries whatever food/unit it had before, and
    // the catalog must not be able to grow from a field the author has stopped
    // looking at. The API guards this too — belt and braces on a write that is
    // irreversible once a Food row exists.
    unit: freeText ? '' : r.unit || '', food: freeText ? '' : r.food || '',
    note: r.note || '',
    qualifier: r.qualifier || '', section: r.section || '', position,
    freeText,
    refRecipeId: r.refRecipeId || undefined,
  }
}
