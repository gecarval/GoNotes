package main

// Note is a single note as stored in the notes table.
type Note struct {
	id    int64
	title string
	body  string
}

func (note Note) Title() string {
	return note.title
}

func (note Note) Description() string {
	cutIndex := 80
	noteBodySize := len(note.body)
	if noteBodySize <= 80 {
		cutIndex = noteBodySize
	}
	return note.body[:cutIndex]
}

func (note Note) FilterValue() string {
	return note.title
}
