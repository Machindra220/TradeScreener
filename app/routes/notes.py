from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, abort
from flask_login import login_required, current_user
from app.models import DayNote, NoteImage
from app.extensions import db
from werkzeug.utils import secure_filename
from flask_wtf.csrf import validate_csrf, CSRFError
from datetime import date, datetime
import os
import uuid

notes_bp = Blueprint('notes', __name__)

# Store note images in their own subfolder — avoids collisions with other app uploads
NOTES_UPLOAD_DIR = os.path.join('app', 'static', 'uploads', 'notes')
NOTES_STATIC_PATH = 'uploads/notes'   # relative to static/


def _migrate_schema():
    """Safely add new columns to existing tables (SQLite ALTER TABLE is limited)."""
    from app.extensions import db as _db
    engine = _db.engine
    new_cols = [
        ("day_notes",   "note_type",        "VARCHAR(50)"),
        ("day_notes",   "tag",              "VARCHAR(200)"),
        ("day_notes",   "updated_at",       "DATETIME"),
        ("note_images", "original_filename","VARCHAR(255)"),
    ]
    with engine.connect() as conn:
        for table, col, col_type in new_cols:
            try:
                conn.execute(_db.text(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}"))
                conn.commit()
            except Exception:
                pass  # column already exists


# Run migration once when blueprint is registered
from flask import Blueprint as _BP
_orig_record = notes_bp.record_once

@notes_bp.record_once
def _on_register(state):
    with state.app.app_context():
        _migrate_schema()


def _save_image(file_obj):
    """Save an uploaded image with a UUID filename; return (stored_filename, original_filename).
    stored_filename is prefixed with 'notes/' so the template can distinguish from legacy flat uploads.
    """
    os.makedirs(NOTES_UPLOAD_DIR, exist_ok=True)
    original = secure_filename(file_obj.filename)
    ext = os.path.splitext(original)[1].lower() or '.jpg'
    basename = f"{uuid.uuid4().hex}{ext}"
    file_obj.save(os.path.join(NOTES_UPLOAD_DIR, basename))
    return f"notes/{basename}", original


# ── Routes ────────────────────────────────────────────────────────────────────

@notes_bp.route('/notes')
@login_required
def notes_page():
    note_type = request.args.get('type', '')
    search    = request.args.get('q', '').strip().lower()
    query = DayNote.query.filter_by(user_id=current_user.id)
    if note_type:
        query = query.filter(DayNote.note_type == note_type)
    notes = query.order_by(DayNote.date.desc(), DayNote.id.desc()).all()
    if search:
        notes = [n for n in notes if search in n.summary.lower()
                 or search in (n.content or '').lower()
                 or search in (n.tag or '').lower()]
    return render_template('notes.html', notes=notes, today=date.today(),
                           active_type=note_type, search=search)


@notes_bp.route('/notes/add', methods=['POST'])
@login_required
def add_note():
    try:
        validate_csrf(request.form.get('csrf_token'))
        note_date_str = request.form.get('date') or str(date.today())
        note_date = date.fromisoformat(note_date_str)
        summary   = request.form.get('summary', '').strip()
        content   = request.form.get('content', '')
        note_type = request.form.get('note_type', 'General')
        tag       = request.form.get('tag', '').strip()

        if not summary or not content:
            flash("Title and content are required.", "error")
            return redirect(url_for('notes.notes_page'))

        new_note = DayNote(
            date=note_date, summary=summary, content=content,
            user_id=current_user.id, note_type=note_type, tag=tag,
            updated_at=datetime.utcnow()
        )
        db.session.add(new_note)
        db.session.commit()

        for img in request.files.getlist('images'):
            if img and img.filename:
                stored, original = _save_image(img)
                db.session.add(NoteImage(filename=stored, original_filename=original, note_id=new_note.id))
        db.session.commit()
        flash("Note saved!", "success")

    except CSRFError:
        flash("Invalid CSRF token.", "error")
    except Exception as e:
        db.session.rollback()
        flash(f"Error saving note: {e}", "error")

    return redirect(url_for('notes.notes_page'))


@notes_bp.route('/notes/edit/<int:id>', methods=['GET', 'POST'])
@login_required
def edit_note(id):
    note = DayNote.query.get_or_404(id)
    if note.user_id != current_user.id:
        abort(403)

    if request.method == 'POST':
        try:
            validate_csrf(request.form.get('csrf_token'))
            note.date      = date.fromisoformat(request.form.get('date') or str(date.today()))
            note.summary   = request.form.get('summary', '').strip()
            note.content   = request.form.get('content', '')
            note.note_type = request.form.get('note_type', 'General')
            note.tag       = request.form.get('tag', '').strip()
            note.updated_at = datetime.utcnow()
            db.session.commit()

            for img in request.files.getlist('images'):
                if img and img.filename:
                    stored, original = _save_image(img)
                    db.session.add(NoteImage(filename=stored, original_filename=original, note_id=note.id))
            db.session.commit()
            flash("Note updated!", "success")

        except CSRFError:
            flash("Invalid CSRF token.", "error")
        except Exception as e:
            db.session.rollback()
            flash(f"Error updating note: {e}", "error")

        return redirect(url_for('notes.notes_page'))

    return render_template('edit_note.html', note=note)


@notes_bp.route('/notes/delete/<int:id>', methods=['POST'])
@login_required
def delete_note(id):
    note = DayNote.query.get_or_404(id)
    if note.user_id != current_user.id:
        abort(403)
    try:
        validate_csrf(request.form.get('csrf_token'))
        for img in note.images:
            _delete_image_file(img.filename)
        db.session.delete(note)
        db.session.commit()
        flash("Note deleted.", "success")
    except CSRFError:
        flash("Invalid CSRF token.", "error")
    except Exception as e:
        db.session.rollback()
        flash(f"Error: {e}", "error")
    return redirect(url_for('notes.notes_page'))


@notes_bp.route('/notes/image/delete/<int:id>', methods=['POST'])
@login_required
def delete_image(id):
    img = NoteImage.query.get_or_404(id)
    if img.note.user_id != current_user.id:
        abort(403)
    try:
        validate_csrf(request.form.get('csrf_token'))
    except CSRFError:
        return jsonify({'success': False, 'error': 'Invalid CSRF token'}), 400

    _delete_image_file(img.filename)
    db.session.delete(img)
    db.session.commit()
    return jsonify({'success': True})


def _delete_image_file(filename):
    """Remove the image file.  New images have a 'notes/' prefix; old ones are flat."""
    if filename.startswith('notes/'):
        path = os.path.join('app', 'static', 'uploads', filename)
    else:
        path = os.path.join('app', 'static', 'uploads', filename)
    try:
        os.remove(path)
    except OSError:
        pass
