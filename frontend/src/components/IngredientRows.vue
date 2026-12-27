<script setup>
// Mealie-style structured ingredient editor: one row per ingredient with
// separate Quantity / Unit / Food / Note fields, add·remove·reorder, and
// autocomplete (ComboBox) against the group's real units + foods. A "Paste list"
// box parses pasted lines into rows via /recipes/parse. A row can also LINK
// another recipe as a component (refRecipeId) — inserted via the recipe picker,
// rendered as a read-only link. v-model is an array of
// { quantity, unit, food, note, refRecipeId, refRecipeName } rows.
import { ref, watch, onMounted, onBeforeUnmount, nextTick } from 'vue'
import { api } from '../api'
import { useUI } from '../stores/ui'
import {
  amountOf, besideLine, claimInLine, isRewritten, parsedRows, readingOf, rowToDisplay, saysMoreThan,
} from '../utils/ingredientEdit'
import ComboBox from './ComboBox.vue'

const props = defineProps({
  modelValue: { type: Array, default: () => [] },
  // The recipe being edited, so it is never suggested as its own component.
  // The server refuses to STORE a self-reference, so offering one would be an
  // offer that cannot be accepted.
  excludeRecipeId: { type: String, default: '' },
})
const emit = defineEmits(['update:modelValue'])
const ui = useUI()

const foods = ref([])
const units = ref([])

function blank() {
  // `qualifier` (the variety: "Vietnamese" in "Vietnamese cinnamon") must be in
  // the blank row: rows are built as { ...blank(), ...r }, so a key missing here
  // is dropped from every row the parent hands in.
  // `sourceText` is the line the paste parser was given. It's UI-only (the
  // backend ignores unknown row keys) and exists so a wrong parse is visible
  // against its ground truth instead of silently landing in the wrong column.
  // `section` ("For the drizzle") likewise: it isn't editable here, but a key
  // missing from blank() is what let the save path rebuild rows without it and
  // wipe every grouping the first time an imported recipe was edited.
  // `freeText` + `display` are the prose lane: the author declares this line to
  // be a sentence, and it is then stored display-only instead of being
  // find-or-created into the shared Food/Unit catalogs. Both MUST be here for
  // the same reason as the keys above — rows are built as { ...blank(), ...r },
  // so a key missing here is dropped from every row the parent hands in, and
  // dropping these two turns the line back into a structured row on save.
  // `loaded` is the stored line and where each field stands in it. A line
  // that cannot be split into the fields is edited as text: `asWritten`.
  return { quantity: '', unit: '', food: '', note: '', qualifier: '', section: '', loaded: null,
           sourceText: '', refRecipeId: '', refRecipeName: '',
           freeText: false, asWritten: false, display: '', out: [] }
}
const rows = ref(props.modelValue.length ? props.modelValue.map((r) => ({ ...blank(), ...r })) : [blank()])

// Emit on edit; re-seed only when the parent pushes different CONTENT (Vue
// proxies the prop, so an identity check would loop forever).
function emitUp() { emit('update:modelValue', rows.value.map((r) => ({ ...r }))) }
watch(rows, emitUp, { deep: true })
watch(() => props.modelValue, (v) => {
  const incoming = JSON.stringify(v || [])
  if (incoming !== JSON.stringify(rows.value)) {
    rows.value = v && v.length ? v.map((r) => ({ ...blank(), ...r })) : [blank()]
    // The pending undo belongs to a list that no longer exists. "Tidy up with AI"
    // and loading a version snapshot both replace the whole list, and a stale
    // Undo there spliced a foreign ingredient into what the user went on to save.
    lastRemoved.value = null
  }
})

onMounted(async () => {
  try { foods.value = (await api.get('/foods')).map((f) => f.name) } catch { /* optional */ }
  try { units.value = (await api.get('/units')).map((u) => u.name) } catch { /* optional */ }
})

// Component "batch" count steps in 0.5 increments (min 0.5).
function stepBatch(r, delta) {
  const v = (Number(r.quantity) || 1) + delta
  r.quantity = String(Math.max(0.5, Math.round(v * 2) / 2))
}
function fmtBatch(q) {
  const n = Number(q) || 1
  return Number.isInteger(n) ? String(n) : n.toFixed(1)
}

// The component row's unit, pluralised against its amount. Reads the row's own
// unit rather than hardcoding "batch": "1 unit of X" is what a cook writes and
// what the server stores, and overprinting "batch" made the word look lost.
function unitLabel(r) {
  const base = singularUnit(r)
  return Number(r.quantity) === 1 ? base : pluralUnit(r)
}

function singularUnit(r) {
  return String(r.unit || 'batch').trim().toLowerCase().replace(/e?s$/, '')
}

// The stepper's accessible name says WHAT it steps, so it has to follow the
// row's unit: "More batches" on a batch row, "More units" on a unit row. The
// label is always plural and never tracks the current amount -- a button whose
// name changes as you press it is harder to follow, not easier.
function pluralUnit(r) {
  const base = singularUnit(r)
  return `${base}${base.endsWith('h') ? 'es' : 's'}`
}

function add() { rows.value.push(blank()) }

// --- Free-text lane ----------------------------------------------------------
// Some ingredients are prose, not data: "a good knob of butter, for finishing",
// "salt and pepper, to taste". Forced through the qty·unit·food grid they land
// in the food box, and the save path find-or-creates the whole sentence as a
// Food — which then shows up in every ingredient autocomplete in the app. This
// toggle lets the author say "this line is a sentence", collapsing the row to
// one wide input that is stored as-is.
//
// Switching carries the text ACROSS rather than clearing it, in both
// directions: the toggle is one click away from the remove button, and a toggle
// that silently emptied the row the user just typed would be a data-loss bug
// with no undo.
// Each direction takes the text from the mode being LEFT and clears that mode's
// field. Keeping the old value "just in case" is what made an out-and-back trip
// silently discard the edit in between: leave the lane, rewrite the food, come
// back, and a stale `display` won and the rewrite was gone.
function toggleFreeText(r) {
  if (r.freeText) {
    // Back to fields: the line becomes the food, which is what the structured
    // editor does with any line it hasn't parsed. Nothing is lost — it is the
    // same text, in the one field wide enough to hold it.
    Object.assign(r, { quantity: '', unit: '', qualifier: '', loaded: null,
                       food: r.display || r.food, display: '', freeText: false })
    return
  }
  // Composed fresh from the fields as they are NOW. rowToDisplay folds the note
  // in ("…, ground"), so clearing it loses nothing and keeps the promise that a
  // free-text row is one line: an invisible note would otherwise keep rendering
  // on the recipe page with no way to edit it.
  // What the line does not say is folded in for the same reason, a food and a
  // variety too: "oat milk" behind "2 cups milk".
  const line = rowToDisplay(r)
  const beside = ['food', 'qualifier', 'note'].filter((f) => !r.out.includes(f)).map((f) => (r[f] || '').trim())
    .filter((text) => saysMoreThan(line, text))
  Object.assign(r, { display: [line, ...beside].join(', '), out: [],
                     note: '', asWritten: false, loaded: null, freeText: true })
}

// Take what stands beside a line out of its row, or put it back.
const AS_ITS = { food: 'as its food', qualifier: 'as its variety', note: 'as its note' }
const GOES_IF = {
  food: 'It goes only if the line now names another food.',
  qualifier: 'It goes only if the line may now be about another food.',
  note: 'It goes only if the line may now be about another food and the note is a claim like “dairy-free”.',
}
function toggleOut(r, field) {
  r.out = r.out.includes(field) ? r.out.filter((f) => f !== field) : [...r.out, field]
}

// --- Keyboard flow -----------------------------------------------------------
// Adding a row used to cost a mouse trip to the button below the list, which at
// 30 rows is a long way from where you're typing. Enter on any field in a row
// opens a fresh one directly beneath and puts the caret in its Quantity box, so
// a whole list can be typed without leaving the keyboard.
const qtyRefs = ref([])
function setQtyRef(el, i) {
  if (el) qtyRefs.value[i] = el
  else delete qtyRefs.value[i]
}
async function addAfter(i) {
  rows.value.splice(i + 1, 0, blank())
  await nextTick()
  qtyRefs.value[i + 1]?.focus()
}

// Removal keeps the row so it can be put back: this is a destructive click with
// no confirm, one tab-stop away from the fields you're editing.
const lastRemoved = ref(null)
function remove(i) {
  const [row] = rows.value.splice(i, 1)
  lastRemoved.value = { row, index: i }
  if (!rows.value.length) rows.value.push(blank())
}
function undoRemove() {
  if (!lastRemoved.value) return
  const { row, index } = lastRemoved.value
  // A blank row auto-added by remove() would otherwise be left stranded above
  // the restored one.
  const onlyBlank = rows.value.length === 1 && !rows.value[0].food
    && !rows.value[0].quantity && !rows.value[0].refRecipeId
    && !rows.value[0].display
  if (onlyBlank) rows.value = []
  rows.value.splice(Math.min(index, rows.value.length), 0, row)
  lastRemoved.value = null
}
function removedLabel(row) {
  return row.refRecipeName || (row.asWritten && row.display) || row.food || row.display || row.sourceText || 'ingredient'
}
function move(i, delta) {
  const j = i + delta
  if (j < 0 || j >= rows.value.length) return
  const [r] = rows.value.splice(i, 1)
  rows.value.splice(j, 0, r)
}

// Rows are keyed by index, so the focused DOM node stays put while its CONTENTS
// move away — a second Alt+Up therefore moved the neighbour back and undid the
// first, capping the shortcut at a one-place nudge. Follow the row: re-focus the
// same field in its new position.
const rowRefs = ref([])
function setRowRef(el, i) {
  if (el) rowRefs.value[i] = el
  else delete rowRefs.value[i]
}
async function moveFocused(i, delta) {
  const j = i + delta
  if (j < 0 || j >= rows.value.length) return
  const label = document.activeElement?.getAttribute?.('aria-label')
  move(i, delta)
  await nextTick()
  const rowEl = rowRefs.value[j]
  const same = label && rowEl ? rowEl.querySelector(`[aria-label="${label}"]`) : null
  ;(same || qtyRefs.value[j])?.focus()
}
function onRowKey(e, i) {
  // Vue's `.alt` modifier does NOT require the other modifiers to be absent, so
  // Ctrl+Alt+Up — a desktop workspace shortcut, and used by some screen readers
  // — was silently reordering the user's ingredients as a side effect.
  if (!e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return
  if (e.key === 'ArrowUp') { e.preventDefault(); moveFocused(i, -1) }
  else if (e.key === 'ArrowDown') { e.preventDefault(); moveFocused(i, 1) }
}

// --- Paste-a-list ---
const showPaste = ref(false)
const pasteText = ref('')
const parsing = ref(false)
async function parsePaste() {
  const lines = pasteText.value.split('\n').map((l) => l.trim()).filter(Boolean)
  if (!lines.length || parsing.value) return
  parsing.value = true
  try {
    const res = await api.post('/recipes/parse', { lines })
    const parsed = parsedRows(res.ingredients).map((r, i) => ({
      ...blank(), ...r, sourceText: res.ingredients[i].display || '',
    }))
    const onlyBlank = rows.value.length === 1 && !rows.value[0].food
      && !rows.value[0].quantity && !rows.value[0].display
    rows.value = onlyBlank ? parsed : rows.value.concat(parsed)
    pasteText.value = ''
    showPaste.value = false
    ui.toast(`Added ${parsed.length} ingredient${parsed.length === 1 ? '' : 's'}`)
  } catch (e) {
    ui.error(e.message || 'Could not parse the list')
  } finally {
    parsing.value = false
  }
}

// --- Recipe component picker ---
const showPicker = ref(false)
const pickerQuery = ref('')
const pickerResults = ref([])
let searchTimer
function onPickerInput() {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(searchRecipes, 200)
}
async function searchRecipes() {
  try {
    const q = encodeURIComponent(pickerQuery.value.trim())
    const res = await api.get(`/search?types=recipe&limit=12&q=${q}`)
    pickerResults.value = res.results || []
  } catch { pickerResults.value = [] }
}
// Which row the picker is linking, or -1 to append a new one. The picker used
// to only ever APPEND, which is why a line you already had could not become a
// component: you had to delete it and re-add, losing the amount and unit you
// had typed. That is the whole reported problem.
const linkTarget = ref(-1)

function openPicker(rowIndex = -1) {
  showPicker.value = true
  linkTarget.value = rowIndex
  // Seed the search with the row's own text when linking an existing line --
  // it is almost always the recipe's name, which is why the row is being
  // linked at all. Saves retyping "Roasted Oxtail Stock with Pressure Cooker
  // Browned Vegetables".
  const row = rowIndex >= 0 ? rows.value[rowIndex] : null
  pickerQuery.value = row ? (row.food || row.display || '').trim() : ''
  pickerResults.value = []
  searchRecipes()
}

//: Units that count whole makings of a recipe. Mirrors
//: `components._MULTIPLE_UNITS` on the server, which is the thing that decides
//: how the amount EXPANDS -- a unit outside this set is read as 1x and the row
//: is flagged, so offering one here would invite the user to create that.
const MULTIPLE_UNITS = ['batch', 'unit', 'portion', 'serving', 'recipe']

// Link `r` into the row at `i`, or append when `i` is -1. Both entry points
// -- the picker and the "you have a recipe called X" hint -- go through here.
//
// They did not, at first: the hint called the picker's handler, which read
// `linkTarget` and found -1, so accepting a suggestion APPENDED a second row
// instead of linking the one it was pointing at. One shared function with the
// index passed explicitly removes the shared mutable state that caused it.
function linkRow(i, r) {
  if (i >= 0 && rows.value[i]) {
    // Link IN PLACE, keeping the amount, unit, note and section the author
    // already wrote. Only `food` is replaced, because the row now references
    // a recipe rather than a food -- which is exactly what the server does
    // with food_id on a ref row.
    const row = rows.value[i]
    const keptUnit = String(row.unit || '').trim().toLowerCase()
    rows.value[i] = {
      ...row,
      food: r.name,
      refRecipeId: r.id,
      refRecipeName: r.name,
      // A quantity of nothing becomes one, so the row reads "1 batch X"
      // rather than "0". An existing amount is kept, as the number the batch
      // stepper shows and steps: "1 1/2" read as 1 there and was saved as 0.
      // One that is no number ("a few") cannot be a count of batches.
      quantity: String(amountOf(row.quantity) || 1),
      // Keep a whole-batch unit as written ("unit" stays "unit"); otherwise
      // fall back to "batch". Keeping "2 cups" here would mean two whole
      // batches of the sub-recipe on every shopping list.
      unit: MULTIPLE_UNITS.includes(keptUnit) ? row.unit : 'batch',
      // A prose line cannot also be a component -- the server enforces the
      // same precedence, so clear it here rather than posting a combination
      // it will silently resolve.
      freeText: false,
      // Nor can a line kept as text. What it said goes into the note, unless
      // it was only the recipe's name.
      ...(row.freeText || row.asWritten ? {
        asWritten: false, loaded: null, display: '',
        note: [row.note, row.display.trim() === r.name ? '' : row.display.trim()]
          .filter(Boolean).join(', '),
      } : {}),
    }
    // The suggestion for this row has been acted on; drop it so the hint does
    // not linger beside the link it produced.
    delete suggestions.value[suggestionKey(row)]
  } else {
    rows.value.push({
      ...blank(), quantity: '1', unit: 'batch', food: r.name,
      refRecipeId: r.id, refRecipeName: r.name,
    })
  }
  showPicker.value = false
  linkTarget.value = -1
}

//: The picker's handler: links whichever row opened it.
function addComponent(r) { linkRow(linkTarget.value, r) }

function unlinkComponent(i) {
  const row = rows.value[i]
  if (!row) return
  // Back to an ordinary row, keeping the recipe's name as the food text so the
  // line still says what it was. Unlinking must not silently empty a row.
  rows.value[i] = {
    ...row, refRecipeId: '', refRecipeName: '',
    food: row.food || row.refRecipeName || '',
  }
}

// --- "this line looks like one of your recipes" ---
//
// The reported problem had two halves. One was that an existing row could not
// be linked (above). The other is that nothing NOTICED: the soup's line named
// a recipe that already existed, spelled identically, and the app said
// nothing. A user who does not know the picker exists never finds it.
//
// Confidence is the server's -- `recipe_resolve`, the same policy every other
// recipe reference in the app uses -- and only HIGH matches come back, so this
// decorates a row at most when it is nearly certain. See the endpoint's
// docstring for why a "maybe" would be worse than silence here.
const suggestions = ref({})

function suggestionKey(row) {
  return String(row?.food || row?.display || '').trim().toLowerCase()
}

function suggestionFor(row) {
  if (!row || row.refRecipeId) return null
  const key = suggestionKey(row)
  if (dismissed.value.has(key)) return null
  return suggestions.value[key] || null
}

// Keys the user has waved away. Survives re-suggestion for the session, so a
// line they decided to leave as plain text is not re-offered on every keystroke
// -- being told twice about a decision you already made is nagging, and the
// picker is still one click away on the row.
const dismissed = ref(new Set())

function dismissSuggestion(row) {
  dismissed.value = new Set(dismissed.value).add(suggestionKey(row))
}

let suggestTimer
async function refreshSuggestions() {
  const texts = rows.value
    .filter((r) => !r.refRecipeId)
    .map((r) => String(r.food || r.display || '').trim())
    .filter(Boolean)
  if (!texts.length) { suggestions.value = {}; return }
  try {
    const res = await api.post('/recipes/component-suggestions',
                               { texts, excludeId: props.excludeRecipeId || '' })
    // Re-key to the same normalisation `suggestionKey` uses, so lookup does
    // not depend on the server echoing the caller's exact casing.
    const next = {}
    for (const [text, match] of Object.entries(res.matches || {})) {
      next[text.trim().toLowerCase()] = match
    }
    suggestions.value = next
  } catch {
    // A failed hint is a non-event: the picker still works and the rows are
    // untouched. Never surface this.
    suggestions.value = {}
  }
}

watch(rows, () => {
  clearTimeout(suggestTimer)
  suggestTimer = setTimeout(refreshSuggestions, 400)
}, { deep: true })

onMounted(refreshSuggestions)
onBeforeUnmount(() => {
  clearTimeout(suggestTimer)
  clearTimeout(searchTimer)
})
</script>

<template>
  <div class="ing-rows">
    <div class="head">
      <span class="lbl">Ingredients</span>
      <div class="grow"></div>
      <button type="button" class="ghost sm" @click="showPaste = !showPaste">
        {{ showPaste ? 'Close' : '📋 Paste list' }}
      </button>
    </div>

    <div v-if="showPaste" class="paste card">
      <textarea v-model="pasteText" rows="5"
        placeholder="Paste ingredients, one per line:&#10;2 cups flour&#10;1 tsp salt&#10;3 eggs"></textarea>
      <div class="row" style="justify-content:flex-end;gap:8px;margin-top:8px">
        <button type="button" class="ghost sm" @click="showPaste = false">Cancel</button>
        <button type="button" class="sm" :disabled="parsing || !pasteText.trim()" @click="parsePaste">
          {{ parsing ? 'Parsing…' : 'Add to rows' }}
        </button>
      </div>
    </div>

    <div class="col-heads">
      <span>Qty</span><span>Unit</span><span>Ingredient</span><span>Note</span><span></span>
    </div>
    <template v-for="(r, i) in rows" :key="i">
      <!-- The row's section ("For the drizzle"), shown where it changes so the
           editor mirrors the read view's grouping. Display-only; editing
           sections is deliberately not built — this label exists so a preserved
           grouping is VISIBLE, not invisible-but-intact. A SIBLING of the row,
           not a child: inside the row grid it collided with the phone layout's
           explicit `.ctl { grid-row: 1 }` placement and orphaned the controls. -->
      <p v-if="r.section && r.section !== rows[i - 1]?.section" class="sec-lbl">{{ r.section }}</p>
      <div :ref="(el) => setRowRef(el, i)"
         class="ing-row" :class="{ 'is-ref': r.refRecipeId, 'is-ftxt': r.freeText || r.asWritten }"
         role="group" :aria-label="`Ingredient ${i + 1} of ${rows.length}`"
         @keydown="onRowKey($event, i)">
      <!-- A line that does not split into the boxes: the line itself is the
           field. The paragraph under the controls says why. -->
      <input v-if="r.asWritten" :ref="(el) => setQtyRef(el, i)" v-model="r.display" class="ftxt"
             :aria-label="`Ingredient ${i + 1} line`" :aria-describedby="`as-written-${i}`"
             @keydown.enter.prevent="addAfter(i)" />
      <template v-else-if="r.refRecipeId">
        <div class="batch">
          <button type="button" class="bstep" :aria-label="`Fewer ${pluralUnit(r)}`" @click="stepBatch(r, -0.5)">−</button>
          <span class="bval tnum">{{ fmtBatch(r.quantity) }}</span>
          <button type="button" class="bstep" :aria-label="`More ${pluralUnit(r)}`" @click="stepBatch(r, 0.5)">+</button>
          <!-- The row's OWN unit, not a hardcoded "batch". "1 unit of X" is
               what a cook writes and the server stores it faithfully; printing
               "batch" over the top made the app look like it had lost the
               word. Only whole-batch units ever reach a component row, so this
               is always a count of makings. -->
          <span class="bunit">{{ unitLabel(r) }}</span>
        </div>
        <div class="food-ref" :title="`Component: ${r.refRecipeName}`">
          <span class="link-ico">🔗</span>{{ r.refRecipeName }}
        </div>
      </template>
      <!-- The prose lane: one wide box holding the line exactly as written.
           There is deliberately no Note field here — the note is part of the
           sentence ("…, for finishing"), and a second box would ask the author
           to split the very line they just said not to split. -->
      <template v-else-if="r.freeText">
        <input :ref="(el) => setQtyRef(el, i)" v-model="r.display" class="ftxt"
               placeholder="e.g. a good knob of butter, for finishing"
               :aria-label="`Ingredient ${i + 1} line`"
               @keydown.enter.prevent="addAfter(i)" />
      </template>
      <template v-else>
        <input :ref="(el) => setQtyRef(el, i)" v-model="r.quantity" class="qty"
               inputmode="decimal" placeholder="Qty" aria-label="Quantity"
               @keydown.enter.prevent="addAfter(i)" />
        <ComboBox v-model="r.unit" class="unit" :options="units" placeholder="Unit"
                  aria-label="Unit" @enter="addAfter(i)" />
        <ComboBox v-model="r.food" class="food" :options="foods" placeholder="e.g. flour"
                  aria-label="Ingredient" @enter="addAfter(i)" />
      </template>
      <input v-if="!r.freeText && !r.asWritten" v-model="r.note" class="note"
             placeholder="Note (optional)" aria-label="Note"
             @keydown.enter.prevent="addAfter(i)" />
      <div class="ctl">
        <!-- Not offered on a component row: that row references a recipe, so
             there is no prose for it to become. -->
        <!-- The accessible NAME is constant and `aria-pressed` carries the
             state. Flipping the name to the opposite action as well announced
             "Use separate fields, pressed" — a double negative that says the
             row is in the mode it would switch to. The title still flips,
             because a mouse tooltip has no pressed state to lean on. -->
        <!-- Link this line to a recipe. The picker opens seeded with the
             row's own text and links IN PLACE, keeping the amount. Offered on
             a component row too, as "change which recipe". -->
        <button type="button" class="icon link-btn" :class="{ on: r.refRecipeId }"
                :aria-label="r.refRecipeId ? 'Change linked recipe' : 'Link this line to a recipe'"
                :title="r.refRecipeId ? 'Change linked recipe' : 'Link to a recipe'"
                @click="openPicker(i)">
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><path d="M6.5 9.5l3-3M7 4.5l1-1a2.5 2.5 0 013.5 3.5l-1 1M9 11.5l-1 1a2.5 2.5 0 01-3.5-3.5l1-1" /></svg>
        </button>
        <button v-if="r.refRecipeId" type="button" class="icon" aria-label="Unlink this recipe"
                title="Unlink — keep the line as plain text" @click="unlinkComponent(i)">
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><path d="M7 4.5l1-1a2.5 2.5 0 013.5 3.5l-1 1M9 11.5l-1 1a2.5 2.5 0 01-3.5-3.5l1-1M3 3l10 10" /></svg>
        </button>
        <button v-if="!r.refRecipeId" type="button" class="icon ftxt-tog"
                :class="{ on: r.freeText }" :aria-pressed="String(!!r.freeText)"
                aria-label="Write this line as free text"
                :title="r.freeText ? 'Use separate fields' : 'Write as one free-text line'"
                @click="toggleFreeText(r)">
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M3 4h10M3 8h10M3 12h6" /></svg>
        </button>
        <button type="button" class="icon" :disabled="i === 0" title="Move up" aria-label="Move up" @click="move(i, -1)">
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 10l4-4 4 4" /></svg>
        </button>
        <button type="button" class="icon" :disabled="i === rows.length - 1" title="Move down" aria-label="Move down" @click="move(i, 1)">
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6l4 4 4-4" /></svg>
        </button>
        <button type="button" class="icon rm" title="Remove" aria-label="Remove" @click="remove(i)">
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8" /></svg>
        </button>
      </div>
      <!-- "You already have a recipe by this name." Appears only on a HIGH
           confidence match (the server's `recipe_resolve` policy, shared with
           every other recipe reference), so it is close to certain rather
           than a guess the user has to adjudicate on every render.
           Dismissible, because being told twice about a line you have decided
           to leave as text is nagging. -->
      <p v-if="suggestionFor(r)" class="link-hint">
        <span class="lh-ico">🔗</span>
        <span class="lh-txt">You have a recipe called
          <strong>{{ suggestionFor(r).name }}</strong></span>
        <button type="button" class="lh-act" @click="linkRow(i, suggestionFor(r))">
          Link it
        </button>
        <!-- A WORD, not a ✕ — the same reason `.src-hide` is a word. The
             row's destructive Remove is a ✕ on the same band, and reusing the
             glyph for "hide a hint" puts a benign and a destructive action
             behind identical affordances. -->
        <button type="button" class="lh-dis" @click="dismissSuggestion(r)">No thanks</button>
      </p>
      <!-- The line the parser was handed, so a wrong split is visible against its
           ground truth. Must come AFTER the controls: it spans every column, so
           in DOM order before them it pushes them onto a grid row of their own. -->
      <p v-if="r.asWritten" :id="`as-written-${i}`" class="src">
        <span class="src-txt">
          Kept as written, because it doesn't split into the boxes. Edit the line itself.
          <template v-if="!r.refRecipeId && !/^\W*\d/.test(r.display)">To use the boxes, start the line with the amount.{{ ' ' }}</template>
          <template v-if="isRewritten(r)">myMeal reads it again when you save.</template>
          <template v-else-if="r.refRecipeId">It links to {{ r.refRecipeName }}.</template>
          <template v-else-if="readingOf(r)">myMeal reads it as “{{ readingOf(r) }}”.</template>
        </span>
      </p>
      <!-- The line has words that no box holds. They stay, so show them. -->
      <p v-else-if="r.loaded?.saysMore" class="src">
        <span class="src-txt">Saved as “{{ rowToDisplay(r) }}”</span>
      </p>
      <p v-else-if="r.sourceText" class="src">
        <span class="src-txt">{{ r.sourceText }}</span>
        <button type="button" class="src-hide" @click="r.sourceText = ''">Hide original</button>
      </p>
      <!-- Said of the old food, outside the boxes, so nothing takes it out. -->
      <p v-if="claimInLine(r)" class="link-hint kept">
        <span class="lh-txt">The line still says {{ claimInLine(r) }}. Is that true of {{ r.food.trim() }}?</span>
      </p>
      <!-- What the row holds and its line does not say. It may be why somebody
           can or cannot eat this, so it never goes unseen. The allergen list
           reads the note, but not the food nor the variety (#116). -->
      <p v-for="b in r.asWritten ? besideLine(r) : []" :key="b.field" class="link-hint kept">
        <span class="lh-txt" aria-live="polite">
          <template v-if="b.out"><s>{{ b.text }}</s> goes when you save.</template>
          <template v-else><strong>{{ b.text }}</strong> is kept {{ AS_ITS[b.field] }}, because the line doesn't say it.
            {{ b.field === 'note' ? 'It can matter for an allergy.' : 'The allergen list does not read it: if it matters, write it in the line.' }}
            <template v-if="isRewritten(r)">{{ GOES_IF[b.field] }}</template></template>
        </span>
        <button type="button" class="lh-dis" :aria-label="b.out ? `Keep it: ${b.text}` : `Take it out: ${b.text}`"
                @click="toggleOut(r, b.field)">{{ b.out ? 'Keep it' : 'Take it out' }}</button>
      </p>
      </div>
    </template>

    <p v-if="lastRemoved" class="undo">
      Removed <strong>{{ removedLabel(lastRemoved.row) }}</strong>.
      <button type="button" class="ghost sm" @click="undoRemove">Undo</button>
    </p>

    <div class="actions">
      <button type="button" class="ghost add" @click="add">＋ Add ingredient</button>
      <button type="button" class="ghost add" @click="openPicker">🔗 Add recipe as component</button>
      <span class="kbd-hint">Enter adds a row · Alt+↑/↓ moves one</span>
      <!-- The feature is otherwise invisible: the toggle is the fourth
           same-weight glyph in its cluster, and nothing names it. Unlike the
           keyboard hint this stays visible on a phone, where there is no hover
           title to fall back on. -->
      <span class="ftxt-hint">☰ writes a row as one free-text line, stored as written</span>
    </div>

    <!-- Recipe picker -->
    <div v-if="showPicker" class="picker card">
      <div class="row" style="gap:8px">
        <input v-model="pickerQuery" class="fill" placeholder="Search your recipes…" @input="onPickerInput" />
        <button type="button" class="ghost sm" @click="showPicker = false">Close</button>
      </div>
      <ul class="picker-list">
        <li v-for="r in pickerResults" :key="r.id" @click="addComponent(r)">
          <span class="pk-name">{{ r.name }}</span>
          <span v-if="r.totalMinutes" class="muted tnum" style="font-size:0.8rem">{{ r.totalMinutes }} min</span>
        </li>
        <li v-if="!pickerResults.length" class="muted" style="cursor:default">No recipes found.</li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.ing-rows { display: flex; flex-direction: column; gap: 6px; }
.head { display: flex; align-items: center; }
.head .lbl { font-weight: 600; font-size: 0.88rem; }
.paste { background: var(--surface-2, var(--surface)); }
.paste textarea { width: 100%; }

/* qty | unit | food (widest) | note | controls
   The qty track was a hardcoded 64px — the only inflexible column in the row —
   leaving ~38px of usable input for "1 1/2", a first-class supported format that
   therefore scrolled inside its own box. It now flexes and grows with large text. */
.col-heads,
.ing-row { display: grid; grid-template-columns: minmax(80px, 0.6fr) 92px minmax(0, 1.7fr) minmax(0, 1fr) 96px; gap: 8px; align-items: center; }
.col-heads { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); padding: 0 2px; }
.ing-row input { width: 100%; }

/* The line the paste parser was handed, under the row it produced. Margin is
   asymmetric on purpose: it belongs to the row ABOVE it, so it must sit closer to
   that row than to the next one. Sized at 0.85rem because the whole job is
   comparing it against 16px inputs — 10-12px text can't do that. There's
   deliberately no "PASTED" eyebrow: it repeated one constant word on every row
   and encoded nothing per row. */
.src {
  grid-column: 1 / -1; display: flex; align-items: baseline; gap: 8px;
  margin: 0 0 12px; font-size: 0.85rem; color: var(--muted);
}
.src-txt { min-width: 0; overflow-wrap: anywhere; }
/* A WORD, not a ✕. The row's destructive Remove is also a ✕ a few hundred px
   away on the same band — reusing the glyph for "hide a hint" put a benign and a
   destructive action behind identical affordances. */
.src-hide {
  flex-shrink: 0; border: 0; background: transparent; padding: 0;
  font: inherit; color: var(--muted); cursor: pointer; text-decoration: underline;
}
.src-hide:hover { color: var(--text); }

/* Full-width inside the row grid, like `.src` — a hint about the line belongs
   under the line, not in a column. */
.link-hint {
  grid-column: 1 / -1; display: flex; align-items: center; gap: 8px;
  margin: 0 0 12px; font-size: 0.85rem; color: var(--text);
}
.lh-ico { flex-shrink: 0; }
.lh-txt { min-width: 0; overflow-wrap: anywhere; }
/* The only button here with a border: accepting is the action, dismissing is
   the way out. One primary per hint. */
.lh-act {
  flex-shrink: 0; font: inherit; cursor: pointer; padding: 2px 10px;
  background: var(--accent-soft); border: 1px solid var(--accent);
  color: var(--accent-text); border-radius: var(--radius-sm);
}
.lh-act:hover { background: var(--accent); color: var(--accent-fg); }
.lh-dis {
  flex-shrink: 0; border: 0; background: transparent; padding: 0;
  font: inherit; color: var(--muted); cursor: pointer; text-decoration: underline;
}
.lh-dis:hover { color: var(--text); }
/* A finger's height, without moving the lines apart. */
.kept .lh-dis { padding: 12px 0; margin: -12px 0; }
/* The link control picks up the accent only when the row IS linked, so the
   button reads as state rather than as a second always-on action. */
.link-btn.on { color: var(--accent-text); }

/* Section label: a quiet line between rows, styled like the read view's
   sub-heading. */
.sec-lbl {
  margin: 6px 0 0;
  font-size: 0.72rem; font-weight: 650; text-transform: uppercase;
  letter-spacing: 0.05em; color: var(--muted);
}

.undo {
  display: flex; align-items: center; gap: 8px; margin: 4px 0 0;
  font-size: 0.85rem; color: var(--muted);
}
.kbd-hint { align-self: center; font-size: 0.76rem; color: var(--muted); }
@media (max-width: 620px) { .kbd-hint { display: none; } }
/* Stays at every width — see the note in the template. */
.ftxt-hint { align-self: center; font-size: 0.76rem; color: var(--muted); }

/* Batch stepper for a component row — spans the qty+unit columns. */
.batch { grid-column: 1 / 3; display: flex; align-items: center; gap: 6px; }
.bstep {
  width: 28px; height: 28px; padding: 0; flex-shrink: 0; line-height: 1;
  border: 1px solid var(--border); background: var(--surface);
  border-radius: 6px; font-size: 1rem; cursor: pointer;
}
.bstep:hover { border-color: var(--accent); color: var(--accent-text); }
.bval { min-width: 2.2ch; text-align: center; font-weight: 700; }
.bunit { color: var(--muted); font-size: 0.85rem; }

.food-ref {
  display: flex; align-items: center; gap: 6px; min-width: 0;
  padding: 8px 10px; font-weight: 600;
  background: var(--accent-soft); border: 1px solid var(--accent);
  color: var(--accent-text); border-radius: var(--radius-sm);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.food-ref .link-ico { flex-shrink: 0; }

/* The prose lane's single input, spanning every field column (qty→note) so the
   row reads as one line rather than a field that happens to be wide. */
.ftxt { grid-column: 1 / 5; }
/* A structural marker, so the mode is encoded by more than colour. Without it
   the only signal that this row is deliberate is one tinted 28px square in a
   cluster of four identical squares, and merged inputs under QTY·UNIT·
   INGREDIENT·NOTE headings read as a rendering fault rather than a choice.
   Deliberately --border, not the accent: this is a dense work surface, and the
   accent is already spoken for by the primary action (and by .food-ref, which
   would make accent-soft mean two different things in one card). */
.ing-row.is-ftxt {
  border-left: 2px solid var(--border);
  padding-left: 12px; margin-left: -14px;
}
/* The toggle states WHICH mode the row is in, so it can't rely on the icon
   alone — it carries aria-pressed, and when on it takes the accent so the mode
   is visible at a glance next to rows that are still structured. */
.ftxt-tog.on { background: var(--accent-soft); color: var(--accent-text); }

.ctl { display: flex; gap: 2px; justify-content: flex-start; }
.icon { display: inline-flex; align-items: center; justify-content: center; width: 28px; height: 28px; padding: 0; border: 0; background: transparent; color: var(--muted); border-radius: 6px; cursor: pointer; }
.icon svg { width: 16px; height: 16px; }
.icon:hover:not(:disabled) { background: var(--surface-2); color: var(--text); }
.icon.rm:hover:not(:disabled) { color: var(--danger); }
.icon:disabled { opacity: 0.25; cursor: default; }
/* Wraps: at 390px the three labels ran past the card edge and were clipped. */
.actions { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin-top: 4px; }
.add { align-self: flex-start; }

.picker { margin-top: 8px; background: var(--surface-2, var(--surface)); }
.picker-list { list-style: none; margin: 10px 0 0; padding: 0; max-height: 240px; overflow: auto; }
.picker-list li { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 8px 10px; border-radius: 6px; cursor: pointer; }
.picker-list li:hover { background: var(--surface); }
.pk-name { font-weight: 600; }

@media (max-width: 620px) {
  .col-heads { display: none; }
  .ing-row { grid-template-columns: 1fr 1fr auto; gap: 8px; }
  .ing-row .food, .ing-row .food-ref, .ing-row .note { grid-column: 1 / -1; }
  /* The input gets a full-width band of its own. Beside the controls (like a
     component row's .batch) it came out ~110px wide — four 40px touch targets
     eat the row — so the one box whose entire purpose is to be wide was the
     narrowest on the page and truncated the line mid-word.
     The control cluster stays on the FIRST band, where it sits on every
     structured row: letting it fall below made the controls jump
     top-of-row/bottom-of-row/top-of-row down a long list. Both bands are
     placed explicitly, because .ctl below pins itself to grid-row 1. */
  .ing-row.is-ftxt .ctl { grid-row: 1; grid-column: 1 / -1; }
  .ing-row .ftxt { grid-row: 2; grid-column: 1 / -1; }
  .ctl { grid-column: 3; grid-row: 1; justify-content: flex-end; }
  .ing-row + .ing-row { border-top: 1px solid var(--border); padding-top: 12px; margin-top: 8px; }
  /* Reorder/remove are 28px targets 2px apart on a phone. The read surface's
     controls were raised for exactly this reason; the editor's were missed. */
  .icon { width: 40px; height: 40px; }
  .ctl { gap: 4px; }
}
</style>
