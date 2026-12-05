package main

import (
	"log"

	tea "charm.land/bubbletea/v2"
)

func (m model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	var cmd tea.Cmd
	var handled bool
	cmds := make([]tea.Cmd, 0, 5)
	switch msg := msg.(type) {
	case refreshMsg:
		m.notesList.StopSpinner()
		cmds = append(cmds, m.notesList.SetItems(msg))
		cmds = append(cmds, m.notesList.NewStatusMessage("Refreshed"))
	case tea.WindowSizeMsg:
		m.notesList.SetSize(msg.Width, msg.Height)
	case tea.KeyPressMsg:
		cmd, handled = modelStateMachine(&m, msg.String())
		cmds = append(cmds, cmd)
	}
	if !handled {
		m.textinput, cmd = m.textinput.Update(msg)
		cmds = append(cmds, cmd)
		m.textarea, cmd = m.textarea.Update(msg)
		cmds = append(cmds, cmd)
	}
	return m, tea.Batch(cmds...)
}

func modelStateMachine(m *model, key string) (tea.Cmd, bool) {
	switch m.state {
	case listView:
		return listViewUpdate(m, key)
	case titleView:
		return titleViewUpdate(m, key)
	case bodyView:
		return bodyViewUpdate(m, key)
	}
	return nil, false
}

func listViewUpdate(m *model, key string) (tea.Cmd, bool) {
	editMode := false
	switch key {
	case "ctrl+c":
		return tea.Quit, true
	case "k":
		m.notesList.CursorUp()
		return nil, true
	case "j":
		m.notesList.CursorDown()
		return nil, true
	case "n":
		m.currNote = Note{}
		editMode = true
	case "enter":
		if n, ok := m.notesList.SelectedItem().(Note); ok {
			m.currNote = n
		}
		editMode = true
	}
	if editMode {
		m.state = titleView
		m.textinput.SetValue(m.currNote.title)
		m.textarea.SetValue(m.currNote.body)
		m.textinput.Focus()
		return nil, true
	}
	return nil, false
}

func titleViewUpdate(m *model, key string) (tea.Cmd, bool) {
	switch key {
	case "ctrl+c":
		m.textarea.Blur()
		m.textinput.Blur()
		m.state = listView
		return nil, true
	case "enter":
		if m.textinput.Value() != "" {
			m.state = bodyView
			m.currNote.title = m.textinput.Value()
			m.textinput.Blur()
			m.textarea.Focus()
			return nil, true
		}
	}
	return nil, false
}

func bodyViewUpdate(m *model, key string) (tea.Cmd, bool) {
	switch key {
	case "ctrl+c":
		m.state = titleView
		m.textarea.Blur()
		m.textinput.Focus()
		return nil, true
	case "ctrl+s":
		m.currNote.body = m.textarea.Value()
		if err := m.store.SaveNote(&m.currNote); err != nil {
			log.Fatalf("Error: %v", err)
		}
		return nil, true
	case "ctrl+z":
		m.textarea.SetValue(m.currNote.body)
		return nil, true
	}
	return nil, false
}
