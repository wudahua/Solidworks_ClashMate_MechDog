"""Read-only mounting hypotheses from the bound, analytic face inventory."""
from collections import Counter
from . import geometry_audit as g, jaw_mounts as mounts

# This budgets only Python geometry comparisons, with no CAD calls.
MAX_COMPARISONS = 250000


def observe(survey, analytic=None):
    parts=survey.get('components',[])
    if (not survey.get('inventory_complete') or survey.get('mates')!=[] or not 2<=len(parts)<=128
            or any(c.get('subassembly') or c.get('parent_component_id') for c in parts)):
        return None
    by={c['component_id']:{**c,'cylinders':[]} for c in parts}
    if len(by)!=len(parts) or len({c['instance'].casefold() for c in parts})!=len(parts):
        return None
    invalid=0
    complete=all(c.get('geometry_complete') is True for c in parts) and not survey.get('skipped')
    if analytic is None:
        for c in parts:
            by[c['component_id']]['cylinders']=c.get('cylinders') or []
    else:
        complete=(not survey.get('skipped') and analytic.get('analytic_geometry_complete') is True
                  and not analytic.get('omitted_faces') and not analytic.get('invalid_faces'))
        for face in analytic['rows']:
            if face.get('kind')!='cylindrical_axis':
                continue
            owner=by.get(face.get('component_id'))
            index=face.get('reference_index')
            if (not owner or face.get('instance')!=owner['instance'] or type(index)!=int or index<0
                    or face.get('reference_owner_instance')!=owner['instance']):
                invalid+=1
                continue
            # An observation ordinal is only used to distinguish faces within this component.
            owner['cylinders'].append(dict(face,entity_id=('observation',index)))
    for part in by.values():
        if mounts.center(part) is None:
            invalid+=1
        invalid+=len(part['cylinders'])-sum(1 for _ in mounts.cylinders(part))
        if len(part['cylinders'])>128:
            complete=False
    rows=[]
    comparisons=0
    truncated=False
    ordered=sorted(by.values(),key=lambda c:c['instance'])
    for part in ordered:
        row=mounts.mounting_row(part)
        if not row:
            continue
        axis,radius,stations=row
        hits=[]
        for host in ordered:
            if host is part:
                continue
            comparisons+=len(stations)*len(host['cylinders'])
            if comparisons>MAX_COMPARISONS:
                truncated=True
                break
            error=mounts.match(row,part,host)
            if error is not None:
                depth=abs(g.dot(axis,g.sub(mounts.center(host),mounts.center(part))))
                hits.append(dict(host=host['instance'],maximum_offset_mm=error*1000,depth_offset_mm=depth*1000))
        if truncated:
            break
        status=('ambiguous' if len(hits)>1 else 'incomplete' if invalid or not complete
                else 'observed_match' if hits else 'unmatched')
        for hit in hits or [dict(host=None)]:
            rows.append(dict(attachment=part['instance'],stations=len(stations),radius_mm=radius*1000,axis=axis,
                             candidate_count=len(hits),status=status,design_intent_proven=False,
                             native_write_reference=False,**hit))
    if truncated:
        # Never report a prefix of the search as the complete set of candidates.
        rows=[]
    counts=Counter({r['attachment']:r['status'] for r in rows}.values())
    return dict(rows=rows,summary=dict(observation_source='analytic_faces' if analytic is not None else 'survey_faces',
                observed_matches=counts['observed_match'],ambiguous=counts['ambiguous'],unmatched=counts['unmatched'],
                incomplete=counts['incomplete'],invalid_observations=invalid,budget_exhausted=truncated,
                observed_search_complete=complete and not invalid and not truncated,
                mechanical_ownership_confirmed=False,write_dispatched=False,
                scope='collinear_paired_cylindrical_faces_with_matching_depth',
                instruction='读取 mounting_hosts 孔列及厚度证据。匹配只提示可能承载件，不能直接认定刚性或静止。多解、缺失或截断需复核，不自动解除固定。'))
