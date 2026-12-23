SELECT e.entity_id,e.display_title,e.year,a.role,a.ordering FROM {entity_person} a JOIN {entity} e ON e.entity_id=a.entity_id
WHERE a.person_id=%(person_id)s ORDER BY e.year DESC NULLS LAST,e.entity_id,a.role
