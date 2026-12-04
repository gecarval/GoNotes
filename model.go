package main

import (
	"log"

	"charm.land/bubbles/v2/list"
	"charm.land/bubbles/v2/textarea"
	"charm.land/bubbles/v2/textinput"
	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
)

type (
	modelState uint
	refreshMsg []list.Item
)

const (
	listView modelState = iota
	titleView
	bodyView
)

type model struct {
	state     modelState
	store     *Store
	notesList list.Model
	currNote  Note
	textarea  textarea.Model
	textinput textinput.Model
}

func newModel(store *Store) model {
	notes, err := store.GetNotes()
	if err != nil {
		log.Fatalf("Error: %v", err)
	}
	d := list.NewDefaultDelegate()
	d.ShowDescription = true
	d.SetSpacing(0)
	d.Styles.SelectedTitle = d.Styles.SelectedTitle.Foreground(
		lipgloss.Color("#6FBF73")).BorderForeground(lipgloss.Color("#6FBF73"))

	var items []list.Item
	for _, note := range notes {
		items = append(items, note)
	}
	notesList := list.New(items, d, 40, 16)
	notesList.Title = "Saved Notes"
	notesList.Styles.Title = notesList.Styles.Title.Background(lipgloss.Color("#3FB6A0"))
	notesList.SetStatusBarItemName("Note", "Notes")
	notesList.InfiniteScrolling = true
	notesList.Filter = list.UnsortedFilter

	return model{
		state:     listView,
		store:     store,
		notesList: notesList,
		textarea:  textarea.New(),
		textinput: textinput.New(),
	}
}

func (m model) Init() tea.Cmd {
	return tea.Batch(
		textinput.Blink,
		textarea.Blink,
	)
}
