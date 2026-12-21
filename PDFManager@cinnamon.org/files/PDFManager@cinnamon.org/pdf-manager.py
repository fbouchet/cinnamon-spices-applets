#!/usr/bin/python3
import os, sys, shutil, subprocess, threading, gettext
import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, GLib

home = os.path.expanduser("~")
gettext.install("PDFManager@cinnamon.org", home + "/.local/share/locale")


# ---------------------------------------------------------------- helpers

def all_threads_are_dead(threads):
	return not any(t.is_alive() for t in threads)


def update_progress(bar):
	bar.pulse()
	return True


def run_cmd(args, link=None):
	"""Run a command given as a list (no shell, so any filename is safe).
	If link is given, the command is expected to write link + '_t', which then
	replaces link -- but only if the command succeeded."""
	result = subprocess.run(args)
	if link is not None:
		tmp = link + '_t'
		if result.returncode == 0 and os.path.isfile(tmp):
			os.replace(tmp, link)
		elif os.path.exists(tmp):
			os.remove(tmp)
	return result.returncode == 0


def wait_with_progress(threads, title, text):
	win = Gtk.Window(title=title)
	win.set_border_width(10)
	bar = Gtk.ProgressBar()
	bar.set_text(text)
	bar.set_show_text(True)
	win.add(bar)
	win.show_all()
	id_time = GLib.timeout_add(50, update_progress, bar)
	while not all_threads_are_dead(threads):
		# Blocks until the next event; the 50 ms pulse timer guarantees one,
		# so this no longer spins the CPU at 100%.
		Gtk.main_iteration_do(True)
	GLib.source_remove(id_time)
	win.destroy()


def error_dialog(primary, secondary=None):
	dialog = Gtk.MessageDialog(message_type=Gtk.MessageType.ERROR,
							   buttons=Gtk.ButtonsType.OK, text=primary)
	if secondary:
		dialog.format_secondary_text(secondary)
	dialog.run()
	dialog.destroy()


def pdftk_is_installed(first):
	if shutil.which('pdftk'):
		return True

	confirm = Gtk.MessageDialog(message_type=Gtk.MessageType.QUESTION,
								buttons=Gtk.ButtonsType.YES_NO,
								text=_('Installation of PDF Toolkit necessary'))
	if first:
		confirm.format_secondary_text(_('Do you want to install PDF toolkit? Your operations will be performed after the installation.'))
	else:
		confirm.format_secondary_text(_('Installation failed. Do you want to try again? Your operations will be performed after the installation.'))
	response = confirm.run()
	confirm.destroy()

	if response == Gtk.ResponseType.YES:
		subprocess.run(['apturl', 'apt://pdftk'])
		return pdftk_is_installed(False)
	return False


def pdf_filter():
	filt = Gtk.FileFilter()
	filt.set_name(_("PDF Files"))
	filt.add_pattern("*.pdf")
	filt.add_pattern("*.PDF")
	return filt


def choose_pdfs(multiple, title=None):
	"""Return the selected files (possibly empty). NB: with multiple selection,
	GTK returns them in the order displayed in the dialog, not click order."""
	dialog = Gtk.FileChooserDialog(title=title or _("Select your PDF..."),
								   action=Gtk.FileChooserAction.OPEN)
	dialog.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
					   Gtk.STOCK_OPEN, Gtk.ResponseType.OK)
	dialog.set_default_response(Gtk.ResponseType.OK)
	dialog.set_select_multiple(multiple)
	dialog.add_filter(pdf_filter())
	response = dialog.run()
	files = dialog.get_filenames()
	dialog.destroy()
	return files if response == Gtk.ResponseType.OK else []


def choose_output(default_name):
	dialog = Gtk.FileChooserDialog(title=_("Save as..."),
								   action=Gtk.FileChooserAction.SAVE)
	dialog.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
					   Gtk.STOCK_SAVE, Gtk.ResponseType.OK)
	dialog.set_default_response(Gtk.ResponseType.OK)
	dialog.set_do_overwrite_confirmation(True)
	dialog.set_current_name(default_name)
	dialog.add_filter(pdf_filter())
	response = dialog.run()
	f = dialog.get_filename()
	dialog.destroy()
	return f if response == Gtk.ResponseType.OK and f else None


def order_files(files):
	"""Show the files in merge order and let the user reorder them.
	Returns the ordered list, or None if cancelled."""
	dialog = Gtk.Dialog(title=_('Merge order'))
	dialog.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
					   Gtk.STOCK_OK, Gtk.ResponseType.OK)
	dialog.set_default_response(Gtk.ResponseType.OK)
	dialog.set_default_size(520, 320)

	store = Gtk.ListStore(str, str)  # displayed name, full path
	for f in files:
		store.append([os.path.basename(f), f])

	view = Gtk.TreeView(model=store)
	view.set_reorderable(True)  # drag and drop
	view.append_column(Gtk.TreeViewColumn(_('File'), Gtk.CellRendererText(), text=0))
	view.set_tooltip_column(1)  # full path on hover
	if len(store):
		view.get_selection().select_path(Gtk.TreePath(0))

	scroll = Gtk.ScrolledWindow()
	scroll.set_vexpand(True)
	scroll.add(view)

	def move(_button, delta):
		model, it = view.get_selection().get_selected()
		if it is None:
			return
		other = model.iter_previous(it) if delta < 0 else model.iter_next(it)
		if other is not None:
			model.swap(it, other)

	up = Gtk.Button(label=_('Move up'))
	up.connect('clicked', move, -1)
	down = Gtk.Button(label=_('Move down'))
	down.connect('clicked', move, 1)
	buttons = Gtk.Box(spacing=6)
	buttons.pack_start(up, False, False, 0)
	buttons.pack_start(down, False, False, 0)

	label = Gtk.Label(label=_('Files are merged from top to bottom. Drag rows or use the buttons to reorder.'))
	label.set_line_wrap(True)
	label.set_xalign(0)

	area = dialog.get_content_area()
	area.set_spacing(6)
	area.set_border_width(6)
	area.pack_start(label, False, False, 0)
	area.pack_start(scroll, True, True, 0)
	area.pack_start(buttons, False, False, 0)

	dialog.show_all()
	response = dialog.run()
	ordered = [row[1] for row in store]
	dialog.destroy()
	return ordered if response == Gtk.ResponseType.OK else None


# ---------------------------------------------------------------- actions

def reduce():
	files = choose_pdfs(True)
	if not files:
		return
	threads = []
	for f in files:
		# gs treats '%' in the output name as a page-number template: escape it.
		out = (f + '_t').replace('%', '%%')
		args = ['gs', '-dBATCH', '-dNOPAUSE', '-q', '-sDEVICE=pdfwrite',
				'-sOutputFile=' + out, f]
		# args= binds f now (the old lambda captured it late -> race condition)
		t = threading.Thread(target=run_cmd, args=(args, f))
		t.start()
		threads.append(t)
	wait_with_progress(threads, _('Reducing PDF'),
					   _('Your PDF are reducing... Don\'t manipulate selected files!'))


def merge():
	if not pdftk_is_installed(True):
		return
	files = choose_pdfs(True, _("Select the PDFs to merge..."))
	if not files:
		return
	files = order_files(files)
	if not files:
		return
	output = choose_output(_('merged') + '.pdf')
	if output is None:
		return
	if os.path.abspath(output) in map(os.path.abspath, files):
		error_dialog(_('The output file cannot be one of the files being merged.'))
		return

	t = threading.Thread(target=run_cmd, args=(['pdftk', *files, 'cat', 'output', output],))
	t.start()
	wait_with_progress([t], _('Merging PDF'),
					   _('Your PDF are merging... Don\'t manipulate selected files!'))


def extract():
	if not pdftk_is_installed(True):
		return
	files = choose_pdfs(False)
	if not files:
		return
	f = files[0]

	win = Gtk.Dialog(title=_('Extract PDF'))
	win.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
					Gtk.STOCK_OK, Gtk.ResponseType.OK)

	e = Gtk.Entry()
	b1 = Gtk.RadioButton(label=_('Extract following pages (example: 1-10 15-17):'))
	b2 = Gtk.RadioButton.new_from_widget(b1)
	b2.set_label(_('Extract even pages'))
	b3 = Gtk.RadioButton.new_from_widget(b1)
	b3.set_label(_('Extract odd pages'))
	b1.connect('toggled', lambda b: e.set_sensitive(b.get_active()))

	vbox = win.get_content_area()
	for w in (b1, e, b2, b3):
		vbox.pack_start(w, True, True, 0)

	win.show_all()
	response = win.run()
	ranges = e.get_text().split()
	win.destroy()
	if response != Gtk.ResponseType.OK:
		return

	if b1.get_active():
		if not ranges:
			error_dialog(_('No pages specified.'))
			return
		selection = ranges
	elif b2.get_active():
		selection = ['even']
	else:
		selection = ['odd']

	output = choose_output(_('extract') + '.pdf')
	if output is None:
		return
	if not run_cmd(['pdftk', f, 'cat', *selection, 'output', output]):
		error_dialog(_('Extraction failed.'), _('Check the page ranges (example: 1-10 15-17).'))


def transform(rotation):
	"""Apply a pdftk rotation ('down', 'left', 'right') to all pages, in place."""
	if not pdftk_is_installed(True):
		return
	for f in choose_pdfs(True):
		run_cmd(['pdftk', f, 'cat', '1-end' + rotation, 'output', f + '_t'], f)


ACTIONS = {
	'-r': reduce,
	'-m': merge,
	'-e': extract,
	'-f': lambda: transform('down'),
	'-rl': lambda: transform('left'),
	'-rr': lambda: transform('right'),
}

if __name__ == '__main__':
	if len(sys.argv) < 2 or sys.argv[1] not in ACTIONS:
		sys.exit('usage: %s {%s}' % (sys.argv[0], '|'.join(ACTIONS)))
	ACTIONS[sys.argv[1]]()
