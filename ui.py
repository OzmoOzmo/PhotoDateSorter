# ui.py - Tkinter GUI replicating the WinForms layout
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import threading
import os
import sys
import config
from photo_sorter import (
    process_files, repair_comments, geo_label_folders, 
    repair_filenames, deduplicate, get_date_photo_taken, 
    get_address_photo_taken, convert_heic_to_jpg, process_face_recognition,
    remove_empty_folders
)

class ConsoleWriter:
    def __init__(self, app, stream):
        self.app = app
        self.stream = stream

    def write(self, text):
        if text:
            self.stream.write(text)
            self.stream.flush()
            self.app.append_console(text)

    def flush(self):
        self.stream.flush()

    def isatty(self):
        return False

class PhotoSorterApp:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Photo Date Sorter V2 - Python")
        self.root.geometry("650x750")
        
        # Dictionary to track Entry widgets for persistence
        self.entry_widgets = {}

        self.setup_ui()
        self.load_entry_values()
        self.n_processed = 0
        self.n_copied = 0

    def setup_ui(self):
        # Configure grid weights for resizing - notebook takes 75%, console takes 25%
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=3)  # 75% for notebook
        self.root.rowconfigure(1, weight=1)  # 25% for console

        # Create notebook (tab control) for the main sections
        self.notebook = ttk.Notebook(self.root)
        self.notebook.grid(row=0, column=0, sticky='nsew', padx=5, pady=5)

        # ============ Tab 1: Single Path Operations ============
        tab1 = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab1, text="Single Path")
        tab1.columnconfigure(1, weight=1)

        tk.Label(tab1, text="Path:").grid(row=0, column=0, sticky='w', padx=5, pady=5)
        self.txt_path = tk.Entry(tab1)
        self.txt_path.grid(row=0, column=1, sticky='ew', padx=5, pady=5)
        self.txt_path.insert(0, config.inputfolder)
        self.register_entry(self.txt_path, 'txt_path')
        tk.Button(tab1, text="...", command=self.browse_path, width=3).grid(row=0, column=2, padx=2)

        tk.Button(tab1, text="Move To date folders", command=self.on_go, width=30).grid(row=1, column=0, columnspan=3, sticky='ew', padx=5, pady=5)
        tk.Button(tab1, text="Repair file dates", command=self.on_repair_dates, width=30).grid(row=2, column=0, columnspan=3, sticky='ew', padx=5, pady=5)
        tk.Button(tab1, text="Remove (1) (2)", command=self.on_repair_filenames, width=30).grid(row=3, column=0, columnspan=3, sticky='ew', padx=5, pady=5)

        # ============ Tab 2: Recursive Path Operations ============
        tab2 = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab2, text="Recursive Ops")
        tab2.columnconfigure(1, weight=1)
        self.notebook.select(1)

        tk.Label(tab2, text="Source Path:").grid(row=0, column=0, sticky='w', padx=5, pady=5)
        self.txt_source = tk.Entry(tab2)
        self.txt_source.grid(row=0, column=1, sticky='ew', padx=5, pady=5)
        self.txt_source.insert(0, config.inputfolder)
        self.register_entry(self.txt_source, 'txt_source')

        tk.Label(tab2, text="Destination Path:").grid(row=1, column=0, sticky='w', padx=5, pady=5)
        self.txt_dest = tk.Entry(tab2)
        self.txt_dest.grid(row=1, column=1, sticky='ew', padx=5, pady=5)
        self.txt_dest.insert(0, config.outputfolder)
        self.register_entry(self.txt_dest, 'txt_dest')

        self.move_var = tk.BooleanVar(value=True)
        tk.Checkbutton(tab2, text="Move (uncheck to copy)", variable=self.move_var).grid(row=2, column=0, columnspan=2, sticky='w', padx=5, pady=5)
        self.reversegeocode_var = tk.BooleanVar(value=True)
        tk.Checkbutton(tab2, text="ReverseGeocode", variable=self.reversegeocode_var).grid(row=2, column=1, columnspan=2, sticky='w', padx=5, pady=5)

        tk.Button(tab2, text="Recursive Move To date folders", command=self.on_go_recursive, width=30).grid(row=3, column=0, columnspan=2, sticky='ew', padx=5, pady=5)

        tk.Label(tab2, text="HEIC Source Path:").grid(row=4, column=0, sticky='w', padx=5, pady=5)
        self.txt_source_heic = tk.Entry(tab2)
        self.txt_source_heic.grid(row=4, column=1, sticky='ew', padx=5, pady=5)
        self.txt_source_heic.insert(0, config.inputfolderHeic)
        self.register_entry(self.txt_source_heic, 'txt_source_heic')

        tk.Label(tab2, text="HEIC Destination Path:").grid(row=5, column=0, sticky='w', padx=5, pady=5)
        self.txt_heic_dest = tk.Entry(tab2)
        self.txt_heic_dest.grid(row=5, column=1, sticky='ew', padx=5, pady=5)
        self.txt_heic_dest.insert(0, config.outputfolderHeic)
        self.register_entry(self.txt_heic_dest, 'txt_heic_dest')

        tk.Button(tab2, text="Convert HEIC to JPG", command=self.on_convert_heic, width=30).grid(row=6, column=0, columnspan=2, sticky='ew', padx=5, pady=5)

        dedup_frame = ttk.LabelFrame(tab2, text="Deduplicate", padding=10)
        dedup_frame.grid(row=7, column=0, columnspan=3, sticky='ew', padx=5, pady=10)
        dedup_frame.columnconfigure(1, weight=1)

        tk.Label(dedup_frame, text="Existing Archive Tree:").grid(row=0, column=0, sticky='w', padx=5, pady=5)
        self.txt_dedup_existing = tk.Entry(dedup_frame)
        self.txt_dedup_existing.grid(row=0, column=1, sticky='ew', padx=5, pady=5)
        self.txt_dedup_existing.insert(0, config.inputfolder)
        self.register_entry(self.txt_dedup_existing, 'txt_dedup_existing')
        tk.Button(dedup_frame, text="...", command=lambda: self.browse_path_for(self.txt_dedup_existing), width=3).grid(row=0, column=2, padx=2)

        tk.Label(dedup_frame, text="New Images Tree:").grid(row=1, column=0, sticky='w', padx=5, pady=5)
        self.txt_dedup_new = tk.Entry(dedup_frame)
        self.txt_dedup_new.grid(row=1, column=1, sticky='ew', padx=5, pady=5)
        self.txt_dedup_new.insert(0, config.inputfolder)
        self.register_entry(self.txt_dedup_new, 'txt_dedup_new')
        tk.Button(dedup_frame, text="...", command=lambda: self.browse_path_for(self.txt_dedup_new), width=3).grid(row=1, column=2, padx=2)

        tk.Label(dedup_frame, text="Duplicate Target:").grid(row=2, column=0, sticky='w', padx=5, pady=5)
        self.txt_duplicate_target = tk.Entry(dedup_frame)
        self.txt_duplicate_target.grid(row=2, column=1, sticky='ew', padx=5, pady=5)
        self.txt_duplicate_target.insert(0, config.outputfolder)
        self.register_entry(self.txt_duplicate_target, 'txt_duplicate_target')
        tk.Button(dedup_frame, text="...", command=lambda: self.browse_path_for(self.txt_duplicate_target), width=3).grid(row=2, column=2, padx=2)

        tk.Button(dedup_frame, text="Deduplicate", command=self.on_dedup, width=30).grid(row=3, column=0, columnspan=3, sticky='ew', padx=5, pady=5)

        empty_frame = ttk.LabelFrame(dedup_frame, text="Remove Empty folders", padding=10)
        empty_frame.grid(row=4, column=0, columnspan=3, sticky='ew', padx=5, pady=10)
        empty_frame.columnconfigure(1, weight=1)

        tk.Label(empty_frame, text="Source Folder:").grid(row=0, column=0, sticky='w', padx=5, pady=5)
        self.txt_empty_source = tk.Entry(empty_frame)
        self.txt_empty_source.grid(row=0, column=1, sticky='ew', padx=5, pady=5)
        self.txt_empty_source.insert(0, config.inputfolder)
        self.register_entry(self.txt_empty_source, 'txt_empty_source')
        tk.Button(empty_frame, text="...", command=lambda: self.browse_path_for(self.txt_empty_source), width=3).grid(row=0, column=2, padx=2)

        tk.Label(empty_frame, text="Target Folder:").grid(row=1, column=0, sticky='w', padx=5, pady=5)
        self.txt_empty_target = tk.Entry(empty_frame)
        self.txt_empty_target.grid(row=1, column=1, sticky='ew', padx=5, pady=5)
        self.txt_empty_target.insert(0, config.outputfolder)
        self.register_entry(self.txt_empty_target, 'txt_empty_target')
        tk.Button(empty_frame, text="...", command=lambda: self.browse_path_for(self.txt_empty_target), width=3).grid(row=1, column=2, padx=2)

        tk.Button(empty_frame, text="Remove Empty folders", command=self.on_remove_empty_folders, width=30).grid(row=2, column=0, columnspan=3, sticky='ew', padx=5, pady=5)

        # ============ Tab 3: Face Recognition ============
        tab3 = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab3, text="Face Recognition")
        tab3.columnconfigure(1, weight=1)

        tk.Label(tab3, text="Source folder:").grid(row=0, column=0, sticky='w', padx=5, pady=5)
        self.txt_face_source = tk.Entry(tab3)
        self.txt_face_source.grid(row=0, column=1, sticky='ew', padx=5, pady=5)
        self.txt_face_source.insert(0, config.face_recognition_source)
        self.register_entry(self.txt_face_source, 'txt_face_source')

        tk.Button(tab3, text="Process Face Recognition", command=self.on_face_recognition, width=30).grid(row=1, column=0, columnspan=2, sticky='ew', padx=5, pady=5)
        tk.Label(tab3, text="Status:").grid(row=2, column=0, sticky='w', padx=5, pady=5)
        self.lbl_face_status = tk.Label(tab3, text="Folders processed: -- | Matches: --")
        self.lbl_face_status.grid(row=2, column=1, sticky='w', padx=5, pady=5)

        # ============ Tab 4: Data Processing ============
        tab4 = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab4, text="Data Processing")
        tab4.columnconfigure(0, weight=1)

        tk.Button(tab4, text="Geoaddress (add locations to folders)", command=self.on_geo_label, width=40).grid(row=0, column=0, sticky='ew', padx=5, pady=5)
        tk.Label(tab4, text="Replaces untagged folders with photo location", font=('TkDefaultFont', 8)).grid(row=1, column=0, sticky='w', padx=5)

        tk.Button(tab4, text="Reapply old Folder Comments", command=self.on_repair_comments, width=40).grid(row=2, column=0, sticky='ew', padx=5, pady=5)
        tk.Label(tab4, text="Untested", font=('TkDefaultFont', 8)).grid(row=3, column=0, sticky='w', padx=5)

        tk.Button(tab4, text="DeDuplicate", command=self.on_dedup, width=40).grid(row=4, column=0, sticky='ew', padx=5, pady=5)

        # ============ Tab 5: Status ============
        tab5 = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab5, text="Status")
        tab5.columnconfigure(1, weight=1)

        tk.Label(tab5, text="Processed:").grid(row=0, column=0, sticky='w', padx=5, pady=5)
        self.lbl_processed = tk.Label(tab5, text="--")
        self.lbl_processed.grid(row=0, column=1, sticky='w')

        tk.Label(tab5, text="Copied:").grid(row=1, column=0, sticky='w', padx=5, pady=5)
        self.lbl_copied = tk.Label(tab5, text="--")
        self.lbl_copied.grid(row=1, column=1, sticky='w')

        # ============ Tab 6: Test Panel ============
        tab6 = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab6, text="Test Panel")
        tab6.columnconfigure(1, weight=1)

        tk.Label(tab6, text="Test file:").grid(row=0, column=0, sticky='w', padx=5, pady=5)
        self.txt_test = tk.Entry(tab6)
        self.txt_test.grid(row=0, column=1, sticky='ew', padx=5, pady=5)
        self.txt_test.insert(0, r"I:\Archive\MyPhotos.CURRENT\Camera\2016\2016-01-01 New Small Oscilloscope\IMG_4858.JPG")
        self.register_entry(self.txt_test, 'txt_test')

        tk.Button(tab6, text="Get Date & Address", command=self.on_test_info, width=30).grid(row=1, column=0, columnspan=2, sticky='ew', padx=5, pady=5)

        tk.Label(tab6, text="Date:").grid(row=2, column=0, sticky='w', padx=5, pady=5)
        self.txt_date_result = tk.Entry(tab6)
        self.txt_date_result.grid(row=2, column=1, sticky='ew', padx=5, pady=5)

        tk.Label(tab6, text="Address:").grid(row=3, column=0, sticky='w', padx=5, pady=5)
        self.txt_addr_result = tk.Entry(tab6)
        self.txt_addr_result.grid(row=3, column=1, sticky='ew', padx=5, pady=5)

        # ============ Console Output (25% height) ============
        console_frame = ttk.LabelFrame(self.root, text="Console Output", padding=10)
        console_frame.grid(row=1, column=0, sticky='nsew', padx=5, pady=5)
        console_frame.columnconfigure(0, weight=1)
        console_frame.rowconfigure(0, weight=1)

        self.console_text = tk.Text(console_frame, height=8, state='disabled', wrap='word', bg='black', fg='white')
        self.console_text.grid(row=0, column=0, sticky='nsew', padx=(0, 0), pady=(0, 0))
        console_scrollbar = ttk.Scrollbar(console_frame, orient='vertical', command=self.console_text.yview)
        console_scrollbar.grid(row=0, column=1, sticky='ns')
        self.console_text['yscrollcommand'] = console_scrollbar.set

    def register_entry(self, entry_widget: tk.Entry, key: str):
        """Register an Entry widget for persistence with a config key.
        ### Entry persistence system - central system that handles all Text Entry widgets.
        - **Dynamic registration**: Any Entry widget can be registered with `self.register_entry(widget, 'key_name')`
        - **Auto-save**: FocusOut event on each Entry triggers automatic save
        - **Config file**: Saves to `entry_config.ini` in the app directory using ConfigParser
        - **Startup restore**: `load_entry_values()` called during init restores all saved paths

        ### How to use it
        Simply add `self.register_entry(self.txt_new_entry, 'txt_new_entry')` after creating any new Entry widget, and it will automatically:
        1. Save whenever the user leaves the field
        2. Restore the value on next app startup
        """
        self.entry_widgets[key] = entry_widget
        # Bind FocusOut event to save on blur
        entry_widget.bind('<FocusOut>', lambda e: self.save_entry_values())

    def save_entry_values(self):
        """Save all registered Entry widget values to config file."""
        import configparser
        config_path = os.path.join(os.path.dirname(__file__), 'entry_config.ini')
        parser = configparser.ConfigParser()
        
        # Load existing config to preserve other settings
        if os.path.exists(config_path):
            parser.read(config_path)
        
        if 'entries' not in parser:
            parser['entries'] = {}
        
        # Save all entry values
        for key, entry_widget in self.entry_widgets.items():
            parser['entries'][key] = entry_widget.get()
        
        # Write to file
        try:
            with open(config_path, 'w') as f:
                parser.write(f)
        except Exception as e:
            print(f"Error saving entry values: {e}")

    def load_entry_values(self):
        """Load all Entry widget values from config file."""
        import configparser
        config_path = os.path.join(os.path.dirname(__file__), 'entry_config.ini')
        parser = configparser.ConfigParser()
        
        if os.path.exists(config_path):
            parser.read(config_path)
        
        # Restore entry values if they exist in config
        if 'entries' in parser:
            for key, entry_widget in self.entry_widgets.items():
                if key in parser['entries']:
                    value = parser['entries'][key]
                    # Clear existing text and insert saved value
                    entry_widget.delete(0, tk.END)
                    entry_widget.insert(0, value)

    def append_console(self, text: str):
        def _append():
            self.console_text.config(state='normal')
            self.console_text.insert('end', text)
            self.console_text.see('end')
            self.console_text.config(state='disabled')
        self.root.after(0, _append)

    def browse_path(self):
        path = filedialog.askdirectory()
        if path:
            self.txt_path.delete(0, tk.END)
            self.txt_path.insert(0, path)

    def browse_path_for(self, entry_widget):
        path = filedialog.askdirectory()
        if path:
            entry_widget.delete(0, tk.END)
            entry_widget.insert(0, path)

    def update_status(self, processed: int, copied: int):
        self.n_processed = processed
        self.n_copied = copied
        self.lbl_processed.config(text=str(processed))
        self.lbl_copied.config(text=str(copied))

    def run_in_thread(self, func, *args, **kwargs):
        def wrapper():
            old_stdout = sys.stdout
            old_stderr = sys.stderr
            sys.stdout = ConsoleWriter(self, old_stdout)
            sys.stderr = ConsoleWriter(self, old_stderr)
            try:
                func(*args, **kwargs)
                self.root.after(0, lambda: messagebox.showinfo("Done", "Operation completed!"))
            except Exception as e:
                self.root.after(0, lambda: messagebox.showerror("Error", str(e)))
            finally:
                sys.stdout = old_stdout
                sys.stderr = old_stderr
        threading.Thread(target=wrapper, daemon=True).start()

    def on_go(self):
        path = self.txt_path.get()
        self.run_in_thread(lambda: process_files(os.path.join(path, "input"), os.path.join(path, "output"), False, True))

    def on_go_recursive(self):
        src = self.txt_source.get()
        dest = self.txt_dest.get()
        move = self.move_var.get()
        reversegeocode_var = self.reversegeocode_var.get()
        self.run_in_thread(process_files, src, dest, move, reversegeocode_var)

    def on_convert_heic(self):
        src = self.txt_source_heic.get()
        heic_dest = self.txt_heic_dest.get()
        self.run_in_thread(convert_heic_to_jpg, src, heic_dest)

    def on_face_recognition(self):
        source = self.txt_face_source.get()

        def worker():#bit complex - just to show status updates in the UI while processing - captures stdout/stderr and updates a label with folders processed count
            old_stdout = sys.stdout
            old_stderr = sys.stderr
            sys.stdout = ConsoleWriter(self, old_stdout)
            sys.stderr = ConsoleWriter(self, old_stderr)
            try:
                processed_count, match_count = process_face_recognition(source)
                self.root.after(0, lambda: self.lbl_face_status.config(text=f"Folders processed: {processed_count} | Matches: {match_count}"))
                self.root.after(0, lambda: messagebox.showinfo("Done", "Face recognition completed!"))
            except Exception as e:
                self.root.after(0, lambda: messagebox.showerror("Error", str(e)))
            finally:
                sys.stdout = old_stdout
                sys.stderr = old_stderr

        threading.Thread(target=worker, daemon=True).start()

    def on_repair_comments(self):
        src = self.txt_source.get()
        dest = self.txt_dest.get()
        self.run_in_thread(repair_comments, src, dest)

    def on_geo_label(self):
        dest = self.txt_dest.get()
        self.run_in_thread(geo_label_folders, dest)

    def on_repair_dates(self):
        path = self.txt_path.get()
        messagebox.showinfo("Info", "Repair dates not fully implemented in this port - uses get_date_photo_taken")

    def on_repair_filenames(self):
        path = self.txt_path.get()
        self.run_in_thread(repair_filenames, path)

    def on_dedup(self):
        existing_tree = self.txt_dedup_existing.get()
        new_tree = self.txt_dedup_new.get()
        duplicate_target = self.txt_duplicate_target.get()
        if not existing_tree:
            messagebox.showwarning("Missing path", "Please select the existing archive tree.")
            return
        if not new_tree:
            messagebox.showwarning("Missing path", "Please select the new images tree.")
            return
        if not duplicate_target:
            messagebox.showwarning("Missing path", "Please select a duplicate target path.")
            return
        self.run_in_thread(deduplicate, existing_tree, new_tree, duplicate_target)

    def on_remove_empty_folders(self):
        source_folder = self.txt_empty_source.get()
        target_folder = self.txt_empty_target.get()
        if not source_folder:
            messagebox.showwarning("Missing path", "Please select a source folder.")
            return
        if not target_folder:
            messagebox.showwarning("Missing path", "Please select a target folder.")
            return
        self.run_in_thread(remove_empty_folders, source_folder, target_folder)

    def on_test_info(self):
        test_file = self.txt_test.get()
        self.txt_date_result.delete(0, tk.END)
        self.txt_date_result.insert(0, str(get_date_photo_taken(test_file)))
        self.txt_addr_result.delete(0, tk.END)
        self.txt_addr_result.insert(0, get_address_photo_taken(test_file))

    def run(self):
        self.root.mainloop()