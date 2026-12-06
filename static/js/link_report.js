(function() {
    // Remove sites from the Bundle using the editor's own delete endpoints:
    // /editor/delete-preview for the itemized confirmation, then /editor/delete.
    // On success the site is also dropped from the link check results file and
    // its row leaves the page.
    //
    // Single Remove: any removable row. Bulk Remove Selected: Failing section
    // only; previews run in parallel (read-only), deletes run one at a time
    // (each rewrites bundledb.json / showcase-data.json).

    var backupCreated = false;  // first delete on this page makes the usual backup
    var busy = false;           // a bulk removal is in progress
    var imagesDeleted = 0;      // image files removed by the latest action

    var modal = document.getElementById('delete-confirm-modal');
    var modalMessage = document.getElementById('delete-confirm-message');
    var modalDetails = document.getElementById('delete-confirm-details');
    var modalOk = document.getElementById('delete-confirm-ok');
    var modalCancel = document.getElementById('delete-confirm-cancel');
    var statusEl = document.getElementById('link-report-status');
    var selectAll = document.getElementById('failing-select-all');
    var btnRemoveSelected = document.getElementById('btn-remove-selected');

    if (!modal) return;  // no results yet

    function escapeHtml(str) {
        var div = document.createElement('div');
        div.textContent = str == null ? '' : String(str);
        return div.innerHTML;
    }

    function postJson(url, body) {
        return fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        }).then(function(r) { return r.json(); });
    }

    function showStatus(msg, isError) {
        statusEl.textContent = msg;
        statusEl.classList.toggle('is-error', !!isError);
        statusEl.style.display = '';
    }

    function closeModal() { modal.style.display = 'none'; }
    modalCancel.addEventListener('click', closeModal);
    document.addEventListener('keydown', function(e) {
        if (e.key === 'Escape' && modal.style.display !== 'none') closeModal();
    });

    function showDeleteConfirm(message, detailsHtml, onConfirm, okLabel) {
        modalMessage.textContent = message;
        modalDetails.innerHTML = detailsHtml || '';
        modalOk.textContent = okLabel || 'DELETE';
        modalOk.onclick = function() {
            closeModal();
            onConfirm();
        };
        modal.style.display = '';
        modalCancel.focus();
    }

    function planRow(label, primary, secondary) {
        return '<div class="delete-plan-row">' +
            '<span class="delete-plan-label">' + escapeHtml(label) + '</span>' +
            '<span class="delete-plan-value">' + escapeHtml(primary) +
            (secondary ? '<br><span class="delete-plan-sub">' + escapeHtml(secondary) + '</span>' : '') +
            '</span></div>';
    }

    // Same breakdown as renderDeletePlan() in editor.js.
    function renderDeletePlan(plan) {
        var willDelete = [];
        var notAffected = [];

        var db = plan.bundledb || {};
        if (db.status === 'delete') {
            var issue = (db.issue || db.issue === 0) ? ' (Issue ' + db.issue + ')' : '';
            willDelete.push(planRow('bundledb.json',
                (db.type || 'entry') + ' — "' + (db.title || '(untitled)') + '"' + issue, db.link || ''));
        } else if (db.status === 'none') {
            notAffected.push(planRow('bundledb.json', 'no matching entry', ''));
        } else {
            notAffected.push(planRow('bundledb.json', 'not touched by a showcase-only delete', ''));
        }

        var sc = plan.showcase || {};
        if (sc.status === 'delete') {
            willDelete.push(planRow('showcase-data.json', '"' + (sc.title || '(untitled)') + '"', sc.link || ''));
        } else if (sc.status === 'none') {
            notAffected.push(planRow('showcase-data.json', 'no matching entry', ''));
        } else {
            notAffected.push(planRow('showcase-data.json', 'not a site entry', ''));
        }

        var out = plan.showcase_output || {};
        if (out.status === 'delete') {
            willDelete.push(planRow('build output', '_site/showcase/' + out.slug + '/', ''));
        } else if (out.status === 'none') {
            notAffected.push(planRow('build output', 'no generated page in _site', ''));
        } else {
            notAffected.push(planRow('build output', 'not a site entry', ''));
        }

        // Image files: deleted only when no other entry still uses them.
        (plan.assets || []).forEach(function(a) {
            if (a.status === 'delete') {
                var n = a.paths.length;
                willDelete.push(planRow(a.kind, a.filename, n + (n === 1 ? ' copy' : ' copies')));
            } else if (a.status === 'shared') {
                notAffected.push(planRow(a.kind, a.filename, 'still used by ' + a.shared_by +
                    (a.shared_by === 1 ? ' other entry' : ' other entries')));
            } else {
                notAffected.push(planRow(a.kind, a.filename, 'no copies on disk'));
            }
        });

        var html = '';
        if (willDelete.length) {
            html += '<div class="delete-plan-section"><h4>Will be deleted</h4>' + willDelete.join('') + '</div>';
        }
        if (notAffected.length) {
            html += '<div class="delete-plan-section delete-plan-unaffected"><h4>Not affected</h4>' +
                notAffected.join('') + '</div>';
        }
        return html;
    }

    // One line per site for the bulk confirmation: what each delete touches.
    function planTargets(plan) {
        var targets = [];
        if ((plan.bundledb || {}).status === 'delete') {
            var issue = plan.bundledb.issue;
            targets.push('bundledb.json' + ((issue || issue === 0) ? ' (Issue ' + issue + ')' : ''));
        }
        if ((plan.showcase || {}).status === 'delete') targets.push('showcase-data.json');
        if ((plan.showcase_output || {}).status === 'delete') {
            targets.push('_site/showcase/' + plan.showcase_output.slug + '/');
        }
        var images = (plan.assets || []).filter(function(a) { return a.status === 'delete'; });
        if (images.length) {
            targets.push(images.length + ' image' + (images.length === 1 ? '' : 's') + ' (' +
                images.map(function(a) { return a.kind; }).join(', ') + ')');
        }
        var shared = (plan.assets || []).filter(function(a) { return a.status === 'shared'; });
        if (shared.length) {
            targets.push('keeps shared ' + shared.map(function(a) { return a.kind; }).join(', '));
        }
        return targets.join(' · ');
    }

    function deleteBody(entry) {
        var body = { link: entry.dataset.link };
        if (entry.dataset.showcaseOnly === 'true') body.showcase_only = true;
        return body;
    }

    function decrement(id) {
        var el = document.getElementById(id);
        if (!el) return;
        var n = parseInt(el.textContent.replace(/,/g, ''), 10) || 0;
        el.textContent = Math.max(0, n - 1).toLocaleString();
    }

    function removeRow(entry) {
        var section = entry.closest('.linkreport-section');
        entry.remove();
        decrement('count-' + entry.dataset.status);
        decrement('count-checked');
        var countEl = section.querySelector('.linkreport-section-count');
        var remaining = section.querySelectorAll('.linkreport-entry').length;
        countEl.textContent = remaining;
        if (remaining === 0) {
            var bulk = section.querySelector('.linkreport-bulk');
            if (bulk) bulk.remove();
            var none = document.createElement('p');
            none.className = 'dbmgmt-no-entries linkreport-none';
            none.textContent = 'None.';
            section.appendChild(none);
        }
        updateSelection();
    }

    // Delete one site. Resolves to a message; rejects with an Error.
    function performDelete(entry) {
        var body = deleteBody(entry);
        body.backup_created = backupCreated;
        return postJson('/editor/delete', body).then(function(data) {
            if (!data.success) throw new Error(data.error || 'Delete failed');
            backupCreated = data.backup_created;
            var link = entry.dataset.link;
            var note = '';
            var out = data.showcase_output;
            if (out && out.status === 'error') {
                note = ' (could not remove _site/showcase/' + out.slug + '/: ' + out.error + ')';
            }
            var assets = data.assets;
            if (assets && assets.errors.length) {
                note += ' (could not delete ' + assets.errors.map(function(e) { return e.path; }).join(', ') + ')';
            }
            imagesDeleted += assets ? assets.deleted.length : 0;
            removeRow(entry);
            // Keep the results file in step; the page already hides sites no
            // longer in the showcase, so a failure here is harmless.
            postJson('/link-report/forget', { link: link }).catch(function() {});
            return note;
        });
    }

    // ----- Single Remove -----

    function imagesNote() {
        return imagesDeleted ? ' Deleted ' + imagesDeleted + ' image file' + (imagesDeleted === 1 ? '' : 's') + '.' : '';
    }

    function removeOne(entry, btn) {
        imagesDeleted = 0;
        btn.disabled = true;
        btn.textContent = 'Removing...';
        performDelete(entry)
            .then(function(note) {
                var files = entry.dataset.showcaseOnly === 'true'
                    ? 'showcase-data.json' : 'bundledb.json and showcase-data.json';
                showStatus('Removed "' + entry.dataset.title + '" from ' + files + '.' + imagesNote() + note, !!note);
            })
            .catch(function(err) {
                btn.disabled = false;
                btn.textContent = 'Remove';
                showStatus('Could not remove "' + entry.dataset.title + '": ' + err.message, true);
            });
    }

    document.addEventListener('click', function(e) {
        var btn = e.target.closest('.linkreport-remove');
        if (!btn || busy) return;
        var entry = btn.closest('.linkreport-entry');
        var message = 'ARE YOU SURE YOU WANT TO DELETE THE SITE NAMED "' +
            (entry.dataset.title || entry.dataset.link) + '"?';

        btn.disabled = true;
        postJson('/editor/delete-preview', deleteBody(entry))
            .then(function(plan) {
                if (!plan || !plan.success) {
                    showStatus('Could not remove "' + entry.dataset.title + '": ' +
                        ((plan && plan.error) || 'unknown error'), true);
                    return;
                }
                showDeleteConfirm(message, renderDeletePlan(plan), function() { removeOne(entry, btn); });
            })
            .catch(function(err) {
                showStatus('Could not check what would be deleted: ' + err.message, true);
            })
            .finally(function() {
                if (btn.textContent === 'Remove') btn.disabled = false;
            });
    });

    // ----- Bulk Remove Selected (Failing section only) -----

    function selectedEntries() {
        var boxes = document.querySelectorAll('.linkreport-select:checked');
        return Array.prototype.map.call(boxes, function(cb) { return cb.closest('.linkreport-entry'); });
    }

    function updateSelection() {
        if (!btnRemoveSelected) return;
        var all = document.querySelectorAll('.linkreport-select');
        var n = selectedEntries().length;
        btnRemoveSelected.textContent = 'Remove Selected (' + n + ')';
        btnRemoveSelected.disabled = busy || n === 0;
        if (selectAll) {
            selectAll.checked = all.length > 0 && n === all.length;
            selectAll.indeterminate = n > 0 && n < all.length;
        }
    }

    document.addEventListener('change', function(e) {
        if (e.target.classList.contains('linkreport-select')) updateSelection();
    });

    if (selectAll) {
        selectAll.addEventListener('change', function() {
            var boxes = document.querySelectorAll('.linkreport-select');
            for (var i = 0; i < boxes.length; i++) boxes[i].checked = selectAll.checked;
            updateSelection();
        });
    }

    function setBusy(on) {
        busy = on;
        var controls = document.querySelectorAll('.linkreport-select, #failing-select-all, .linkreport-remove');
        for (var i = 0; i < controls.length; i++) controls[i].disabled = on;
        updateSelection();
    }

    function removeMany(entries) {
        imagesDeleted = 0;
        setBusy(true);
        var removed = 0;
        var failures = [];
        var notes = [];

        // One at a time: each delete rewrites the data files.
        var chain = Promise.resolve();
        entries.forEach(function(entry, i) {
            chain = chain.then(function() {
                showStatus('Removing ' + (i + 1) + ' of ' + entries.length + ': "' + entry.dataset.title + '"...', false);
                return performDelete(entry)
                    .then(function(note) {
                        removed++;
                        if (note) notes.push('"' + entry.dataset.title + '"' + note);
                    })
                    .catch(function(err) {
                        failures.push('"' + entry.dataset.title + '": ' + err.message);
                    });
            });
        });

        chain.then(function() {
            setBusy(false);
            var msg = 'Removed ' + removed + ' site' + (removed === 1 ? '' : 's') + '.' + imagesNote();
            if (failures.length) msg += ' Could not remove ' + failures.length + ': ' + failures.join('; ') + '.';
            if (notes.length) msg += ' ' + notes.join('; ') + '.';
            showStatus(msg, failures.length > 0 || notes.length > 0);
        });
    }

    if (btnRemoveSelected) {
        btnRemoveSelected.addEventListener('click', function() {
            var entries = selectedEntries();
            if (!entries.length || busy) return;

            btnRemoveSelected.disabled = true;
            btnRemoveSelected.textContent = 'Checking...';
            Promise.all(entries.map(function(entry) {
                return postJson('/editor/delete-preview', deleteBody(entry))
                    .then(function(plan) { return { entry: entry, plan: plan }; })
                    .catch(function(err) { return { entry: entry, plan: { success: false, error: err.message } }; });
            })).then(function(results) {
                updateSelection();
                var ok = results.filter(function(r) { return r.plan && r.plan.success; });
                var bad = results.filter(function(r) { return !(r.plan && r.plan.success); });

                var html = '';
                if (ok.length) {
                    html += '<div class="delete-plan-section delete-plan-scroll"><h4>Will be deleted</h4>' +
                        ok.map(function(r) {
                            return planRow(r.entry.dataset.title || r.entry.dataset.link,
                                planTargets(r.plan), r.entry.dataset.link);
                        }).join('') + '</div>';
                }
                if (bad.length) {
                    html += '<div class="delete-plan-section delete-plan-unaffected"><h4>Can\'t be removed</h4>' +
                        bad.map(function(r) {
                            return planRow(r.entry.dataset.title || r.entry.dataset.link,
                                (r.plan && r.plan.error) || 'unknown error', r.entry.dataset.link);
                        }).join('') + '</div>';
                }
                if (!ok.length) {
                    showStatus('None of the selected sites can be removed.', true);
                    return;
                }
                var message = 'ARE YOU SURE YOU WANT TO DELETE THESE ' + ok.length + ' SITE' +
                    (ok.length === 1 ? '' : 'S') + '?';
                showDeleteConfirm(message, html, function() {
                    removeMany(ok.map(function(r) { return r.entry; }));
                }, 'DELETE ' + ok.length);
            });
        });
    }

    updateSelection();
})();
