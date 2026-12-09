import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { avoidToggleFocus, blurAfterToggle, guardSlideKey, spaceActivatesFocusedControl } from './pageKeys.ts'

const button = { tagName: 'BUTTON' }
const checkbox = { tagName: 'INPUT', type: 'checkbox' }
const search = { tagName: 'INPUT', type: 'search' }
const text = { tagName: 'INPUT', getAttribute: (name: string) => name === 'type' ? 'text' : null }

describe('space page turns leave recording toggles alone', () => {
  it('treats Train me, Follow me, and other buttons as Space activators', () => {
    assert.equal(spaceActivatesFocusedControl(button), true)
    assert.equal(spaceActivatesFocusedControl({ tagName: 'SPAN', closest: () => button }), true)
    assert.equal(spaceActivatesFocusedControl({ tagName: 'DIV', getAttribute: (name: string) => name === 'role' ? 'button' : null }), true)
    assert.equal(spaceActivatesFocusedControl({ tagName: 'DIV', getAttribute: (name: string) => name === 'role' ? 'switch' : null }), true)
    assert.equal(spaceActivatesFocusedControl(checkbox), true)
    assert.equal(spaceActivatesFocusedControl({ tagName: 'INPUT', type: 'radio' }), true)
  })

  it('still lets a nickname or lyric field receive Space', () => {
    assert.equal(spaceActivatesFocusedControl(search), false)
    assert.equal(spaceActivatesFocusedControl(text), false)
    assert.equal(spaceActivatesFocusedControl({ tagName: 'TEXTAREA' }), false)
    assert.equal(spaceActivatesFocusedControl({ tagName: 'SELECT' }), false)
    assert.equal(spaceActivatesFocusedControl({ tagName: 'DIV', isContentEditable: true }), false)
    assert.equal(spaceActivatesFocusedControl(null), false)
    assert.equal(spaceActivatesFocusedControl({ tagName: 'DIV' }), false)
  })

  it('cancels Space on a focused toggle and turns the page without a manual mark', () => {
    let prevented = 0
    const effect = guardSlideKey(
      { code: 'Space', target: button, preventDefault: () => { prevented += 1 } },
      1,
      4,
    )
    assert.equal(prevented, 1)
    assert.deepEqual(effect, { type: 'next', manual: false })
  })

  it('cancels Space on the last page so the toggle does not stop the take', () => {
    let prevented = 0
    const effect = guardSlideKey(
      { code: 'Space', target: checkbox, preventDefault: () => { prevented += 1 } },
      3,
      4,
    )
    assert.equal(prevented, 1)
    assert.deepEqual(effect, { type: 'stay' })
  })

  it('does not cancel Space in a text field, and arrow keys stay manual corrections', () => {
    let prevented = 0
    const typed = guardSlideKey(
      { code: 'Space', target: search, preventDefault: () => { prevented += 1 } },
      0,
      3,
    )
    assert.equal(prevented, 0)
    assert.deepEqual(typed, { type: 'next', manual: false })
    const forward = guardSlideKey(
      { code: 'ArrowRight', target: button, preventDefault: () => { prevented += 1 } },
      0,
      3,
    )
    assert.equal(prevented, 0)
    assert.deepEqual(forward, { type: 'next', manual: true })
    const back = guardSlideKey(
      { code: 'ArrowLeft', target: button, preventDefault: () => { prevented += 1 } },
      2,
      3,
    )
    assert.deepEqual(back, { type: 'prev' })
    const stuck = guardSlideKey(
      { code: 'ArrowLeft', target: null, preventDefault: () => { prevented += 1 } },
      0,
      3,
    )
    assert.equal(prevented, 0)
    assert.deepEqual(stuck, { type: 'stay' })
  })

  it('drops focus after a click and does not steal a right-click', () => {
    let blurred = 0
    const toggle = { blur() { blurred += 1 } }
    blurAfterToggle(toggle)
    assert.equal(blurred, 1)
    blurAfterToggle(null)
    let prevented = 0
    avoidToggleFocus({ button: 0, preventDefault: () => { prevented += 1 } })
    avoidToggleFocus({ button: 2, preventDefault: () => { prevented += 1 } })
    assert.equal(prevented, 1)
  })
})
