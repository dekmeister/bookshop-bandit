---
name: shelf-photo
description: Catalogue books from shelf photos (and drain queued catalogue tasks) with the bookshop-bandit CLI. Use when the user shares a bookshelf photo, asks to add books from a photo, or asks to process the book catalogue queue.
---

# shelf-photo (pointer)

This file only makes the skill available as `/shelf-photo` in this repository.
The procedure is kept in one place and is not copied here.

1. Read `../../../skills/shelf-photo/SKILL.md`, resolved against this skill's base
   directory (that is `skills/shelf-photo/SKILL.md` at the repository root).
2. Follow it, applying whatever the user asked for: a photo and location, or the
   queue.
3. Relative paths inside it, such as `../_shared/`, are relative to
   `skills/shelf-photo/`, not to this file's folder. So the shared material is in
   `skills/_shared/` at the repository root.

If that file cannot be read, say so and stop. Do not work from memory or make up
the procedure.
