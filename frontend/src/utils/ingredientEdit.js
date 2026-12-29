// Pure transforms between ingredients and the structured editor rows of
// RecipeDetail, RecipeBuilder and RecipeImport. They live here, not in a view,
// because this is the round-trip that silently destroys data: the editor sends
// every ingredient back from its row on save, so whatever a row does not carry
// is WIPED by the first unrelated edit. It happened to `qualifier`, `section`,
// and the words of a line that fit no field ("2 dozen eggs" became "2 egg").
//
// THE RULE: editing one field never changes or drops words that belong to
// another. So a line is never written again from its fields. Each field is
// found in the line when the row is built (`splitLine`), and an edit replaces
// those words where they stand (`patchLine`). A line whose fields cannot all
// be found in it is not split at all: the row is `asWritten`, its text is the
// line itself, and IngredientRows says so.
//
// Every row that comes from a line is built by `ingredientToRow`, whichever
// screen it is for. Rows built by hand elsewhere are how the words were lost.

const FIELDS = ['quantity', 'unit', 'qualifier', 'food', 'note']
const said = (value) => String(value ?? '').trim()

// Canonical unit -> the other ways a line spells it. The same table as
// `_SPELLINGS` in backend/app/services/units.py; test_editor_round_trip.py
// compares them.
export const UNIT_SPELLINGS = {
  ml: ['millilitre', 'milliliter', 'cc'],
  l: ['litre', 'liter'],
  tsp: ['teaspoon', 'ts'],
  tbsp: ['tablespoon', 'tbs', 'tbl'],
  'fl oz': ['fluid ounce', 'floz', 'fl. oz.', 'fl. oz'],
  cup: ['c'],
  pint: ['pt'],
  quart: ['qt'],
  gallon: ['gal'],
  g: ['gram', 'gramme', 'gr', 'gm'],
  kg: ['kilogram', 'kilo'],
  oz: ['ounce'],
  lb: ['pound', '#'],
  package: ['pkg'],
}
// Words that stand in an amount without being a number.
const AMOUNT_WORDS = new Set((
  'a an one two three four five six seven eight nine ten eleven twelve dozen '
  + 'dozens half quarter third couple few several some pair about around approx '
  + 'approximately roughly to taste or and plus up at least more x of '
  + 'pinch dash handful '
  + Object.entries(UNIT_SPELLINGS).flat(2).join(' ')).split(/[ .]+/))
const SMALL_WORDS = new Set(['a', 'an', 'the', 'or', 'and', 'of', 'to', 'for', 'in', 'as'])

// --- reading a line ----------------------------------------------------------

const tokensOf = (text) => [...text.matchAll(/\p{N}+|\p{L}[\p{L}\p{M}]*(?:['’]\p{L}+)*/gu)]
  .map((m) => ({ word: m[0], start: m.index, end: m.index + m[0].length }))

const isNumber = (word) => /^\p{N}/u.test(word)

// "eggs" and "egg", "leaves" and "leaf", "purée" and "puree": the catalog holds
// one and the line may hold the other.
function stem(word) {
  const w = word.toLowerCase().normalize('NFD').replace(/\p{M}/gu, '').replace(/’/g, "'")
  if (w.length < 4) return w
  if (/(?:ies|y)$/.test(w)) return w.replace(/(?:ies|y)$/, 'i')
  if (/(?:lea|loa|hal)ves$/.test(w)) return `${w.slice(0, -3)}f`
  if (/(?:s|x|z|ch|sh|o)es$/.test(w)) return w.slice(0, -2)
  return /[^s]s$/.test(w) ? w.slice(0, -1) : w
}

function isBalanced(text) {
  let depth = 0
  for (const ch of text) {
    if ('([{'.includes(ch)) depth += 1
    if (')]}'.includes(ch)) depth -= 1
    if (depth < 0) return false
  }
  return depth === 0
}

// Where the words of `text` stand in the line, in that order with nothing
// between them. The brackets they came with belong to them.
function placesOf(line, tokens, text) {
  const wanted = tokensOf(text)
  if (!wanted.length) return []
  const before = text.slice(0, wanted[0].start)
  const after = text.slice(wanted[wanted.length - 1].end)
  const places = []
  for (let i = 0; i + wanted.length <= tokens.length; i += 1) {
    if (!wanted.every((w, k) => stem(w.word) === stem(tokens[i + k].word))) continue
    let { start } = tokens[i]
    let { end } = tokens[i + wanted.length - 1]
    if (before && line.slice(0, start).endsWith(before)) start -= before.length
    if (after && line.startsWith(after, end)) end += after.length
    if (isBalanced(line.slice(start, end))) places.push({ start, end })
  }
  return places
}

const overlap = (a, b) => a && b && a.start < b.end && b.start < a.end

function placeOfUnit(line, tokens, unit, taken) {
  const spellings = [unit, ...(UNIT_SPELLINGS[unit.toLowerCase()] || [])]
  const places = spellings.flatMap((s) => placesOf(line, tokens, s))
    .filter((p) => !taken.some((t) => overlap(t, p)))
    .sort((a, b) => a.start - b.start || b.end - a.end)
  if (!places.length) return null
  const [first] = places
  return line[first.end] === '.' ? { ...first, end: first.end + 1 } : first
}

// Every number written in an amount: 2 and 3 for "2-3", 1.5 for "1 1/2".
const numbersIn = (text) => (text.match(
  /\d+\s+\d+\/\d+|\d+\s*[½⅓⅔¼¾⅛⅜⅝⅞]|\d+\/\d+|[½⅓⅔¼¾⅛⅜⅝⅞]|\d+(?:\.\d+)?/g) || []).map(amountOf)

const isAmountWord = (word) => isNumber(word) || AMOUNT_WORDS.has(word.toLowerCase())
  || AMOUNT_WORDS.has(stem(word))

// Where the amount stands: what the line opens with, up to `end`, less the
// words at the back of it that are about the food ("2 dozen | large" eggs). In
// front of a batch of a recipe there are none: "a double" batch.
function placeOfAmount(line, tokens, end, isBatch) {
  const front = tokens.filter((t) => t.end <= end)
  while (!isBatch && front.length && !isAmountWord(front[front.length - 1].word)) front.pop()
  if (!front.length) return null
  const last = front[front.length - 1]
  const start = line.search(/[\p{L}\p{N}(.]/u)
  const stop = line[last.end] === ')' && last.end < end ? last.end + 1 : last.end
  return { start, end: stop }
}

// Where each field of a row stands in its line, or null when the line cannot
// be split into those fields without guessing.
function splitLine(line, fields, quantity, isBatch) {
  const tokens = tokensOf(line)
  const places = { quantity: null, unit: null, qualifier: null, food: null, note: null }

  if (fields.note) {
    places.note = placesOf(line, tokens, fields.note).pop() || null
    // A note that is nowhere in the line stays beside it; one that is there in
    // pieces cannot be edited in it.
    if (!places.note && !isApart(line, fields.note)) return null
  }
  const free = (found) => found.filter((p) => !overlap(p, places.note))
  const foods = free(placesOf(line, tokens, fields.food))
  if (foods.length > 1) return null
  places.food = foods[0] || null
  if (fields.unit) {
    places.unit = placeOfUnit(line, tokens, fields.unit, [places.food, places.note])
    if (!places.unit) return null
  }
  if (fields.qualifier) {
    places.qualifier = free(placesOf(line, tokens, fields.qualifier))
      .find((p) => !overlap(p, places.food) && !overlap(p, places.unit)) || null
    if (!places.qualifier) return null
  }
  if (fields.food && !places.food) {
    places.food = placeOfOtherName(line, tokens, places)
    if (!places.food) return null
  }

  const first = Math.min(line.length, ...Object.values(places).filter(Boolean).map((p) => p.start))
  places.quantity = placeOfAmount(line, tokens, first, isBatch)
  const amount = places.quantity ? line.slice(places.quantity.start, places.quantity.end) : ''
  // "2" of "2,5" is no amount.
  if (!isBalanced(amount)
    || (amount && /^[.,/]\p{N}/u.test(line.slice(places.quantity.end)))) return null
  const stored = said(quantity)
  const number = amountOf(stored)
  if (number === null && stored) {
    if (amount !== stored) return null      // a draft that holds "2 dozen"
  } else if (number) {
    const numbers = numbersIn(amount)
    if (!amount || (numbers.length
      && !numbers.some((n) => n !== null && Math.abs(n - number) < 0.01))) return null
  }
  const rest = tokens.filter((t) => !Object.values(places).some((p) => overlap(p, t)))
  if (!amount && rest.some((t) => isNumber(t.word))) return null
  return { places, amount, saysMore: rest.some((t) => t.word.toLowerCase() !== 'of') }
}

// Whether a text has an amount in it. A row whose "food" has one ("dozen
// eggs", "butter 100g") is not split: typing another food would lose it.
const COUNTS = /^(?:an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozens?|half|quarter|third|couple|few|several|some)$/i
const statesAmount = (text) => tokensOf(
  text.replace(/\d+(?:\.\d+)?\s?%|\bfive[ -]spice\b|\bhalf[ -]and[ -]half\b|\bhalf[ -]fat\b|\b00 flour\b/gi, ' '),
).some((t) => isNumber(t.word) || COUNTS.test(t.word))

// The food under a name the catalog does not use ("scallions" for its "green
// onion"): only when one word is all there is where the food has to be.
function placeOfOtherName(line, tokens, { unit, qualifier, note }) {
  let from = Math.max(0, ...[unit, qualifier].filter(Boolean).map((p) => p.end))
  if (!from) {
    const front = tokens.findIndex((t) => !isAmountWord(t.word))
    from = front > 0 ? tokens[front - 1].end : 0
  }
  const stop = line.slice(from).search(/[,;(]/)
  const to = Math.min(note ? note.start : line.length, stop < 0 ? line.length : from + stop)
  const names = tokens.filter((t) => t.start >= from && t.end <= to && t.word.toLowerCase() !== 'of')
  return names.length === 1 && !isNumber(names[0].word)
    ? { start: names[0].start, end: names[0].end } : null
}

// Whether a note says something the line does not say at all.
function isApart(line, note) {
  const words = new Set(tokensOf(line).map((t) => stem(t.word)))
  return !tokensOf(note).some((t) => !SMALL_WORDS.has(t.word.toLowerCase()) && words.has(stem(t.word)))
}

// Whether a text has a word that the line does not: "fat free" beside "milk
// (3.5% fat)". What the line says itself is edited with it.
export function saysMoreThan(line, text) {
  const words = new Set(tokensOf(said(line)).map((t) => stem(t.word)))
  return tokensOf(said(text)).some((t) => !SMALL_WORDS.has(t.word.toLowerCase()) && !words.has(stem(t.word)))
}

// --- writing a line ----------------------------------------------------------

function glue(before, after) {
  if (/[ \t]$/.test(before) || !before) return before + after.replace(/^\s+/, '')
  return /[^\s(]$/.test(before) && /^[\p{L}\p{N}(.]/u.test(after) ? `${before} ${after}` : before + after
}

// `line` with the words of each edited field replaced, and no other.
function patchLine({ line, fields, places }, row) {
  const at = (...ends) => ends.find((p) => p)?.end ?? 0
  const edits = []
  FIELDS.forEach((field, order) => {
    const text = said(row[field])
    if (text === fields[field]) return
    const place = places[field]
    if (place) {
      let { start, end } = place
      if (!text) {
        if (field === 'unit') end += /^\s+of\b/i.exec(line.slice(end))?.[0].length || 0
        if (field === 'note') {
          if (line[start - 1] === '(' && line[end] === ')') { start -= 1; end += 1 }
          start -= /[\s,;]*$/.exec(line.slice(0, start))[0].length
        }
      }
      edits.push({ start, end, text, order })
    } else if (text) {
      const point = {
        quantity: 0,
        unit: at(places.quantity),
        qualifier: places.food?.start ?? at(places.unit, places.quantity),
        food: at(places.unit, places.quantity),
        note: line.length,
      }[field]
      edits.push({ start: point, end: point, text: field === 'note' && line ? `, ${text}` : text, order })
    }
  })
  edits.sort((a, b) => a.start - b.start || a.order - b.order)
  let out = ''
  let from = 0
  let digitsTouch = false
  const add = (text) => {
    if (text) out = digitsTouch && /\d$/.test(out) ? out + text : glue(out, text)
    digitsTouch = false
  }
  for (const { start, end, text } of edits) {
    // The line's own words go in as they stand, "200g" without a space too.
    add(line.slice(from, start))
    add(text)
    digitsTouch = end > start && /^\p{L}/u.test(line.slice(end))
    from = end
  }
  add(line.slice(from))
  return out.replace(/\s+([,;])/g, '$1').replace(/^[\s,;]+/, '').trimEnd()
}

export function rowToDisplay(r) {
  if (r.freeText || r.asWritten) return said(r.display)
  if (r.loaded) return isEdited(r) ? patchLine(r.loaded, r) : r.loaded.line
  return compose(r)
}

const isEdited = (r) => FIELDS.some((f) => said(r[f]) !== r.loaded.fields[f])

// The line of a row that never had one: typed into the boxes just now.
function compose(r) {
  // The variety belongs in front of the food, the way a person writes it:
  // "2 tsp Vietnamese cinnamon", not "2 tsp cinnamon, Vietnamese".
  const d = [r.quantity, r.unit, r.qualifier, r.food].map(said).filter(Boolean).join(' ')
  return [d, said(r.note)].filter(Boolean).join(', ')
}

// What the boxes of an `asWritten` row would hold, for its notice.
export const readingOf = (r) => (held(r, 'food')
  ? [r.quantity, r.unit, held(r, 'qualifier'), held(r, 'food')].map(said).filter(Boolean).join(' ') : '')
// Whether that row's line has been edited, so that the reading is out of date.
export const isRewritten = (r) => !!r.asWritten && said(r.display) !== r.loaded?.line
// What such a row holds beside its line: a food ("oat milk" for a line that
// says "milk"), a variety or a note. Nothing on the screen but the notice shows
// it, and it may be what decides who can eat it. So it stays when the line is
// edited, until somebody takes it out there (`out`) or names another food.
export const besideLine = (r) => ['food', 'qualifier', 'note']
  .filter((f) => r.loaded?.beside.includes(f))
  .map((field) => ({ field, text: said(r[field]), out: isOut(r, field) }))
const isOut = (r, field) => !!r.out?.includes(field)
const held = (r, field) => (isOut(r, field) ? '' : said(r[field]))
const kept = (r, field) => (r.loaded?.beside.includes(field) ? held(r, field) : '')

// --- building a row ----------------------------------------------------------

const nameOf = (value) => said(value && typeof value === 'object' ? value.name : value)

// THE row builder. `i` is an ingredient as the API serializes it, as a version
// snapshot holds it, or as a parser returns it: unit and food are objects in
// the first and strings in the others. The first shows its line with a weight
// added, or scaled; `stored` is what the database holds, and what an edit is of.
export function ingredientToRow(i) {
  const { display, quantity } = i.stored || i
  const line = said(display)
  const row = {
    quantity: quantity || '', unit: nameOf(i.unit), food: nameOf(i.food),
    note: i.note || '', qualifier: i.qualifier || '', section: i.section || '',
    freeText: false, asWritten: false, display: '', loaded: null,
  }
  const refRecipeId = i.refRecipe?.id || i.refRecipeId
  // Declared prose. Read from the serialized flag, NEVER from "has no food":
  // emptiness means "an importer couldn't structure this line", and `readRows`
  // parses those. A component link is the more structured reading, so it wins.
  if (i.freeText && !refRecipeId) {
    return { ...row, quantity: '', unit: '', food: '', freeText: true, display: display || '' }
  }
  if (refRecipeId) {
    // A snapshot names no recipe, so what its line calls it has to do.
    row.food = i.refRecipe?.name || row.food || nameInLine(line, row) || line || 'recipe'
    Object.assign(row, { refRecipeId, refRecipeName: row.food })
  }
  if (!line) return row

  const fields = Object.fromEntries(FIELDS.map((f) => [f, said(row[f])]))
  const split = row.food && (refRecipeId || !statesAmount(row.food)) ? splitLine(line, fields, quantity, !!refRecipeId) : null
  const loaded = { line, fields, quantity: quantity || 0,
    beside: ['food', 'qualifier', 'note'].filter((f) => saysMoreThan(line, fields[f])
      && !(f === 'food' && refRecipeId)) }
  if (!split) return { ...row, asWritten: true, display: line, loaded }
  // The stored number, unless the line opens with more than that ("2 dozen",
  // "2-3", "three"): then what it opens with. A stepper can only show a number.
  const number = amountOf(split.amount)
  if (!refRecipeId && split.amount
      && (number === null || Math.abs(number - (Number(quantity) || 0)) >= 0.01)) {
    row.quantity = split.amount
    fields.quantity = split.amount
  }
  return { ...row, loaded: { ...loaded, places: split.places, saysMore: split.saysMore } }
}

function nameInLine(line, { unit, note }) {
  const tokens = tokensOf(line)
  const place = unit ? placeOfUnit(line, tokens, unit, []) : null
  const rest = line.slice(place ? place.end : placeOfAmount(line, tokens, line.length)?.end || 0)
    .replace(/^\s+of\b/i, '').trim()
  return note && rest.endsWith(`, ${note}`) ? rest.slice(0, -note.length - 2) : rest
}

// The parser reads one number and one unit off the front of a line, and hands
// back all the rest as "the food", so that a client which keeps nothing else
// loses nothing: "dozen eggs, beaten". Here the line keeps it, and the food box
// is for the food; typing over the rest would lose it. '' when what is left
// may still hold some of the amount ("good knobs of butter"): the line is then
// edited whole, and stays without a food, as an import leaves it.
function foodOf(p, line) {
  if (!Number(p.quantity) && statesAmount(line)) return ''
  let food = said(p.food)
  if (p.prefix && food.startsWith(`${p.prefix} `)) food = food.slice(p.prefix.length + 1)
  food = food.replace(/^(?:dozens?\s+)?(?:of\s+)?/i, '').split(/[,;([]/)[0].trim()
  return /^x\b/i.test(food) || statesAmount(food) || (!p.unit && /\sof\s/i.test(food)) ? '' : food
}

// Rows for lines the parser has just read: a paste, a draft.
export const parsedRows = (parsed) => parsed.map((p) => parsedRow(p, said(p.display), {}))

// A row as the parser read its line. `was` is what the row held before. What of
// that stays beside another line, the server says.
function parsedRow(p, line, was) {
  const own = (field) => (p.stays ? said(p.stays[field]) : kept(was, field))
  const note = own('note') || (was.note && !kept(was, 'note') && (!was.loaded
    || line.toLowerCase().includes(was.note.toLowerCase())) ? was.note : '')
  const lifted = p.note && !note.includes(p.note) ? p.note : ''
  const row = ingredientToRow({
    ...p, food: own('food') || foodOf(p, line), display: line, section: was.section,
    qualifier: own('qualifier') || p.qualifier || '',
    note: [note, lifted].filter(Boolean).join(', '),
    refRecipe: was.refRecipeId ? { id: was.refRecipeId, name: was.refRecipeName } : undefined,
  })
  return p.gone?.length ? { ...row, dropped: p.gone } : row
}

// What went when the rows were settled, in words.
export const droppedFrom = (rows) => rows.filter((r) => r.dropped?.length).map(
  (r) => `${r.dropped.map((t) => `“${t}”`).join(' and ')} went, because the line now says “${rowToDisplay(r)}”.`)
  .join(' ')

// Rows for a whole recipe. A line with no food is one an importer could not
// structure, so `parse` (lines -> rows of /recipes/parse) reads it first; when
// that fails the row stays as written.
export function readRows(ingredients, parse) {
  return reread((ingredients || []).map(ingredientToRow), parse,
    (r) => r.asWritten && !r.food && !r.refRecipeId)
}

// The same rows, ready to send: a line that was edited as text says something
// else now, so its amount, unit and food are read from it again. So is one whose
// food was taken out: the line's own takes its place.
export async function settleRows(rows, parse) {
  return keepWhatIsTrue(await reread(rows, parse, (r) => isRewritten(r) || isOut(r, 'food')), parse)
}

// A row whose food was changed in its box: "dairy-free" was said of the milk,
// not of the cheddar. What was edited along with the food is about the new one.
const notEdited = (r, field) => (said(r[field]) === r.loaded.fields[field] ? said(r[field]) : '')
const hasAnotherFood = (r) => !!r.loaded && !r.refRecipeId
  && !notEdited(r, 'food') && !!(notEdited(r, 'note') || notEdited(r, 'qualifier'))

async function keepWhatIsTrue(rows, parse) {
  const asked = rows.filter(hasAnotherFood)
  if (!asked.length) return rows
  const was = asked.map((r) => ({
    display: r.loaded.line, qualifier: notEdited(r, 'qualifier'), note: notEdited(r, 'note') }))
  try {
    // (The line without them, or it would say them itself.)
    const parsed = await parse(asked.map((r) => rowToDisplay({ ...r, note: '', qualifier: '' })), was)
    const settled = new Map(asked.map((r, n) => [r, parsed[n]?.gone?.length ? {
      ...r, dropped: parsed[n].gone,
      ...(was[n].note && { note: parsed[n].stays.note }),
      ...(was[n].qualifier && { qualifier: parsed[n].stays.qualifier }),
    } : r]))
    return rows.map((r) => settled.get(r) || r)
  } catch { return rows /* as in reread */ }
}

async function reread(rows, parse, which) {
  const at = rows.map((r, k) => (which(r) && said(r.display) ? k : -1)).filter((k) => k >= 0)
  if (!at.length) return rows
  const out = rows.slice()
  try {
    const parsed = await parse(at.map((k) => said(rows[k].display)), at.map((k) => (
      { display: rows[k].loaded?.line || '', food: kept(rows[k], 'food'),
        qualifier: kept(rows[k], 'qualifier'), note: kept(rows[k], 'note') })))
    parsed.forEach((p, n) => {
      if (at[n] !== undefined) out[at[n]] = parsedRow(p, said(rows[at[n]].display), rows[at[n]])
    })
  } catch { /* the line itself is kept, and the server reads what it can */ }
  return out
}

// The rows after "Tidy up with AI", and what to tell the person about it. `ask`
// sends lines to the model, and says for each answer which `line` it is of. A
// line that got no sure answer stays as it was. Free text and linked recipes are
// held out: to restructure them is what their author opted out of.
export async function tidiedRows(rows, ask) {
  const at = rows.map((r, k) => (!r.freeText && !r.refRecipeId && rowToDisplay(r) ? k : -1)).filter((k) => k >= 0)
  if (!at.length) return null
  const out = rows.map(({ dropped, ...r }) => r)      // (it has been told)
  const invented = []
  const answered = new Set()
  let count = 0
  for (const proposed of await ask(at.map((k) => rowToDisplay(rows[k])))) {
    const k = at[proposed.line]
    const claims = proposed.invented || []
    if (k === undefined || !(said(proposed.food) || claims.length)) continue
    answered.add(k)
    invented.push(...claims.map((t) => `“${t}” for “${rowToDisplay(rows[k])}”`))
    if (!said(proposed.food)) continue        // (what is left says no food)
    out[k] = tidiedRow(rows[k], proposed)
    count += 1
  }
  const left = at.length - answered.size
  return { rows: out, count, said: [
    invented.length && `The AI added ${invented.join(' and ')}. The line doesn't say that, so it was left out.`,
    left && `${left === 1 ? '1 line was' : `${left} lines were`} left as before, because the AI gave no clear answer for ${left === 1 ? 'it' : 'them'}.`,
  ].filter(Boolean).join(' ') }
}

// Of a row whose food was changed in its box: what its line still says of who may
// eat it, outside the boxes ("250 ml milk (dairy-free)"). It is the person's own
// text and may be true of the new food, so it is asked and not taken out. The
// words are the common ones of `_CLAIM_RE` in the backend's ingredient_rows.py.
const CLAIM = new RegExp([
  /(?<!\b(?:not|non|nicht|pas)[- ])\b(?:(?:contains? )?(?:no|without|ohne|keine?|sans)|free (?:of|from)) [^,;()[\]]+/,
  /(?<!\b(?:not|non|nicht|pas)[- ])\b(?:[\p{L}]+[- ]free(?![- ](?:range|run|of|from)\b)|\p{L}+frei(?:e[mnrs]?)?|non-?dairy|plant[- ]based)(?!\p{L})/,
  /(?<!\b(?:not|non|nicht|pas)[- ])\b(?:vegan|vegetarian|halal|kosher)(?!\p{L})/,
].map((r) => r.source).join('|'), 'iu')
export function claimInLine(r) {
  if (!r.loaded || r.asWritten || r.freeText || r.refRecipeId || !said(r.food) || notEdited(r, 'food')) return ''
  return said(rowToDisplay({ ...r, food: '', qualifier: '', note: '' }).match(CLAIM)?.[0])
}

// A row whose fields an AI has filled in. The line stays the author's.
export function tidiedRow(was, proposed) {
  if (!said(proposed.food)) return was
  const line = rowToDisplay(was)
  // It was shown the line alone, so what the row says beyond it is not in there.
  const own = (field) => (saysMoreThan(line, was[field]) ? held(was, field) : '')
  const [food, qualifier, note] = ['food', 'qualifier', 'note'].map(own)
  return ingredientToRow({
    ...proposed, display: line, section: was.section, freeText: false,
    food: food || proposed.food,
    // (A variety is one of its food: "whole" of the milk, not of the oat milk.)
    qualifier: qualifier || (food ? '' : proposed.qualifier),
    note: [proposed.note, said(proposed.note).includes(note) ? '' : note].filter(Boolean).join(', '),
  })
}

// Whether a row says anything. A free-text row and one kept as written may
// have neither food nor amount, and dropping them deletes the ingredient.
export const isFilled = (r) => !!(r.freeText || r.asWritten ? said(r.display) || r.refRecipeId
  : said(r.food) || said(r.quantity) || r.refRecipeId)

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

// An amount that is not a number goes as it was typed: the API reads what
// number and unit it can from it, and the line keeps the rest. One that nobody
// edited goes back as it was stored.
function quantityOf(r) {
  if (r.loaded && said(r.quantity) === r.loaded.fields.quantity) return r.loaded.quantity
  return amountOf(r.quantity) ?? (said(r.quantity) || 0)
}

// Turn an editor row back into the shape PUT /recipes/:id accepts. Every field
// the serializer emits and the API stores must appear here, or editing wipes it.
export function rowToPayload(r, position) {
  const freeText = !!r.freeText
  // Blanked for a free-text row rather than merely ignored server-side: a row
  // toggled INTO the lane still carries whatever food/unit it had before, and
  // the catalog must not grow from a field the author has stopped looking at.
  // Blanked too for a line rewritten as text that nothing has read since, but
  // for what the line never said.
  const lineOnly = freeText || isRewritten(r)
  const field = (f) => (isRewritten(r) ? kept(r, f) : held(r, f))
  return {
    display: rowToDisplay(r),
    quantity: lineOnly ? 0 : quantityOf(r),
    unit: lineOnly ? '' : r.unit || '', food: freeText ? '' : field('food'),
    note: held(r, 'note'),
    qualifier: field('qualifier'), section: r.section || '', position,
    freeText,
    refRecipeId: r.refRecipeId || null,   // said, also when there is none: that unlinks
  }
}
