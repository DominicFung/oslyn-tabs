import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { detectKey } from '../../aws/lambdas/util/detectKey.ts'
import { displayedChords, resolveImportedKeys } from './importChords.ts'
import { getChordByNumber, spellStoredChord, transpose } from './oslyn.ts'

const SHEET = 'D    A    F#m    E'
const detect = (sheet: string) => detectKey(sheet)?.key || null

describe('imported chords match the key menu', () => {
  it('moves a placeholder C to the detected key and shows the written chords', () => {
    const choice = resolveImportedKeys({
      slotKey: 'C',
      previousChartKey: 'C',
      previousChart: '',
      chordSheet: SHEET,
      detect,
    })
    assert.equal(choice.chordSheetKey, 'A')
    assert.equal(choice.jamKey, 'A')
    assert.deepEqual(displayedChords(SHEET, choice.chordSheetKey, choice.jamKey), ['D', 'A', 'F#m', 'E'])
  })

  it('transposes into a key the player already chose', () => {
    const inC = resolveImportedKeys({
      slotKey: 'C',
      previousChartKey: 'C',
      previousChart: '',
      chordSheet: SHEET,
      userChoseKey: true,
      detect,
    })
    assert.equal(inC.jamKey, 'C')
    assert.equal(inC.chordSheetKey, 'A')
    assert.deepEqual(displayedChords(SHEET, inC.chordSheetKey, inC.jamKey), ['F', 'C', 'Am', 'G'])

    const inE = resolveImportedKeys({
      slotKey: 'E',
      previousChartKey: 'C',
      previousChart: '',
      chordSheet: SHEET,
      userChoseKey: true,
      detect,
    })
    assert.equal(inE.jamKey, 'E')
    assert.deepEqual(displayedChords(SHEET, inE.chordSheetKey, inE.jamKey), ['A', 'E', 'C#m', 'B'])
  })

  it('uses a refetched song key when the import event has not been deployed yet', () => {
    const choice = resolveImportedKeys({
      slotKey: 'C',
      previousChartKey: 'C',
      previousChart: '',
      chordSheet: SHEET,
      detectedKey: '',
      refetchedKey: 'A',
    })
    assert.equal(choice.chordSheetKey, 'A')
    assert.equal(choice.jamKey, 'A')
    assert.deepEqual(displayedChords(SHEET, choice.chordSheetKey, choice.jamKey), ['D', 'A', 'F#m', 'E'])
  })
})

describe('minor chart keys', () => {
  const am = 'Am    G    Am'
  const progression = 'F    G    Em    Am'

  it('keeps the written chords when the jam is in Am', () => {
    assert.deepEqual(displayedChords(am, 'Am', 'Am'), ['Am', 'G', 'Am'])
    assert.deepEqual(displayedChords(progression, 'Am', 'Am'), ['F', 'G', 'Em', 'Am'])
  })

  it('displays Am a minor third up in C', () => {
    assert.deepEqual(displayedChords(am, 'Am', 'C'), ['Cm', 'Bb', 'Cm'])
  })

  it('displays Am a fifth up in D', () => {
    assert.deepEqual(displayedChords(am, 'Am', 'D'), ['Dm', 'C', 'Dm'])
    assert.deepEqual(displayedChords(progression, 'Am', 'D'), ['Bb', 'C', 'Am', 'Dm'])
  })

  it('leaves major keys on the same spelling', () => {
    assert.deepEqual(displayedChords(SHEET, 'A', 'A'), ['D', 'A', 'F#m', 'E'])
    assert.deepEqual(displayedChords(SHEET, 'A', 'C'), ['F', 'C', 'Am', 'G'])
    assert.deepEqual(displayedChords(SHEET, 'A', 'E'), ['A', 'E', 'C#m', 'B'])
  })

  it('keeps the minor suffix when a key is transposed', () => {
    assert.equal(transpose('Am', 0), 'Am')
    assert.equal(transpose('Am', 2), 'Bm')
    assert.equal(transpose('F#m', 1), 'Gm')
    assert.equal(transpose('Bbm', 2), 'Cm')
    assert.equal(transpose('C', 2), 'D')
  })

  it('does not spell a missing degree as the tonic', () => {
    assert.equal(getChordByNumber(null, false, 'C'), null)
    assert.equal(getChordByNumber(null, true, 'C'), null)
    assert.equal(spellStoredChord({ chord: null, isMinor: true, written: 'Fmaj7' }, 'C'), 'Fmaj7')
    assert.deepEqual(displayedChords(progression, 'H', 'C'), ['F', 'G', 'Em', 'Am'])
  })
})
