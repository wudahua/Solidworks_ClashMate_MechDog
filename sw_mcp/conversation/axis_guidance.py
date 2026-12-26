"""Read-only native joint-axis hints; never a degree-of-freedom certificate."""
import math


def annotate_flexible_axes(rows, inventory, motion='rotary'):
    from ..assembly_connections import _line_matches
    if not inventory.get('inventory_complete') or not inventory.get('source_files_unchanged'):
        return
    flex_layers=[l for l in inventory.get('layers', []) if l.get('solving_mode')==1]
    for layer in flex_layers:
        if not layer.get('configuration_matched'):
            continue
        definition=layer.get('flexible_definition') or {}
        if definition.get('status')!='document_observation':
            continue
        prefix=layer['instance']+'/'
        if motion=='linear':
            dist_by_pair={}
            for lim in definition.get('distance_limits', []):
                if (lim.get('assembly_root_indices') or lim.get('error',0)!=0 or lim.get('warning')
                        or lim.get('status')!='observed' or lim.get('suppressed') is not False):
                    continue
                pair=lim.get('components') or []
                if len(pair)==2 and pair[0]!=pair[1] and lim.get('maximum_distance_m',0)>lim.get('minimum_distance_m',0):
                    dist_by_pair[frozenset(prefix+n for n in pair)]=lim
            for pin in definition.get('concentric', []):
                if pin.get('error')!=0 or pin.get('warning') is not False:
                    continue
                owners=frozenset(prefix+n for n in pin['components'])
                lim=dist_by_pair.get(owners)
                axes=pin.get('occurrence_axes', [])
                if not lim or len(axes)!=2 or len(owners)!=2 or {p['instance'] for p in axes}!=set(owners):
                    continue
                guide_axis=unit(axes[0].get('axis_global'))
                if not guide_axis or not parallel(guide_axis, unit(axes[1].get('axis_global'))):
                    continue
                mate_kind=pin.get('mate_kind','concentric')
                for row in rows:
                    if frozenset((row['component_name'],row['reference_name']))!=owners:
                        continue
                    if not parallel(unit(row.get('axis_global')), guide_axis):
                        continue
                    row.update(recommended_from_native_mate_axis=True,axis_evidence=dict(
                        scope='distance_limited_coaxial_slider_in_selected_flexible_occurrence',
                        mate_kind=mate_kind,occurrence=layer['instance'],
                        native_feature_id=pin['native_feature_id'],
                        distance_limit_feature_id=lim['native_feature_id'],
                        shared_document_instances=layer['shared_document_instances'],
                        flexible_branch_count=len(flex_layers),
                        solve_required=True,degrees_of_freedom_status='unknown',write_authorized=False))
                    row['reason']+=' 该直线方向与该柔性实例内距离限位同轴导向轴线一致。仍须核对行程边界及支链运动。'
            for owners,lim in dist_by_pair.items():
                if lim.get('planar_prismatic_guide') is not True:
                    continue
                guide_axis=unit(lim.get('axis_global'))
                if not guide_axis:
                    continue
                for row in rows:
                    if row.get('recommended_from_native_mate_axis'):
                        continue
                    if frozenset((row['component_name'],row['reference_name']))!=owners:
                        continue
                    if not parallel(unit(row.get('axis_global')), guide_axis):
                        continue
                    row.update(recommended_from_native_mate_axis=True,axis_evidence=dict(
                        scope='distance_limited_planar_prismatic_slider_in_selected_flexible_occurrence',
                        mate_kind='planar_prismatic_guide',occurrence=layer['instance'],
                        native_feature_id=lim['native_feature_id'],
                        distance_limit_feature_id=lim['native_feature_id'],
                        shared_document_instances=layer['shared_document_instances'],
                        flexible_branch_count=len(flex_layers),
                        solve_required=True,degrees_of_freedom_status='unknown',write_authorized=False))
                    row['reason']+=' 该直线方向与该柔性实例内平面导向距离限位轴线一致。仍须核对行程边界及支链运动。'
            if not definition.get('distance_limits') and not definition.get('angle_limits'):
                for pin in definition.get('concentric', []):
                    if pin.get('error')!=0 or pin.get('warning') is not False or not (pin.get('unbounded_coaxial_slider') is True or pin.get('anti_rotation_planar_guide') is True):
                        continue
                    owners=frozenset(prefix+n for n in (pin.get('components') or []))
                    axes=pin.get('occurrence_axes', [])
                    if len(axes)!=2 or len(owners)!=2 or {p.get('instance') for p in axes}!=set(owners):
                        continue
                    guide_axis=unit(axes[0].get('axis_global'))
                    if not guide_axis or not parallel(guide_axis, unit(axes[1].get('axis_global'))):
                        continue
                    mate_kind=pin.get('mate_kind','concentric')
                    for row in rows:
                        if row.get('recommended_from_native_mate_axis'):
                            continue
                        if frozenset((row['component_name'],row['reference_name']))!=owners:
                            continue
                        if not parallel(unit(row.get('axis_global')), guide_axis):
                            continue
                        row.update(recommended_from_native_mate_axis=True,axis_evidence=dict(
                            scope='unbounded_coaxial_anti_rotation_slider_in_selected_flexible_occurrence',
                            mate_kind=mate_kind,occurrence=layer['instance'],
                            native_feature_id=pin['native_feature_id'],
                            shared_document_instances=layer['shared_document_instances'],
                            flexible_branch_count=len(flex_layers),
                            max_trial_travel_mm=3.0,
                            solve_required=True,degrees_of_freedom_status='unknown',write_authorized=False))
                        row['reason']+=' 该直线方向与该柔性实例内无限位防转同轴滑移轴线一致（仅限≤3mm有界小步试算）。仍须核对支链运动及干涉。'
                for slider in definition.get('unbounded_prismatic_sliders', []):
                    if slider.get('axial_locked') is not False:
                        continue
                    pair=slider.get('components') or []
                    owners=frozenset(prefix+n for n in pair)
                    guide_axis=unit(slider.get('axis_global'))
                    if len(owners)!=2 or not guide_axis:
                        continue
                    for row in rows:
                        if row.get('recommended_from_native_mate_axis'):
                            continue
                        if frozenset((row['component_name'],row['reference_name']))!=owners:
                            continue
                        if not parallel(unit(row.get('axis_global')), guide_axis):
                            continue
                        row.update(recommended_from_native_mate_axis=True,axis_evidence=dict(
                            scope='unbounded_planar_prismatic_slider_in_selected_flexible_occurrence',
                            mate_kind='planar_prismatic_guide',occurrence=layer['instance'],
                            planar_mate_count=slider.get('planar_mate_count'),
                            shared_document_instances=layer['shared_document_instances'],
                            flexible_branch_count=len(flex_layers),
                            max_trial_travel_mm=3.0,
                            solve_required=True,degrees_of_freedom_status='unknown',write_authorized=False))
                        row['reason']+=' 该直线方向与该柔性实例内无限位平面棱柱导轨滑移轴线一致（仅限≤3mm有界小步试算）。仍须核对支链运动及干涉。'
            continue
        valid_pins=[]
        for pin in definition.get('concentric', []):
            if pin.get('locked') is not False or pin.get('error')!=0 or pin.get('warning') is not False:
                continue
            owners={prefix+n for n in pin['components']}
            axes=pin.get('occurrence_axes', [])
            if (len(axes)!=2 or len(owners)!=2 or {p['instance'] for p in axes}!=owners
                    or not all(unit(p.get('axis_global')) for p in axes)
                    or not _line_matches(axes[0],axes[1])):
                continue
            valid_pins.append((owners,axes[0],pin))
            mate_kind=pin.get('mate_kind','concentric')
            scope=('coaxial_datum_axis_pin_in_selected_flexible_occurrence' if mate_kind=='datum_axis_coincident'
                   else 'both_cylinders_in_selected_flexible_occurrence')
            for row in rows:
                if ({row['component_name'],row['reference_name']}!=owners or
                        not _line_matches(row['drive'],axes[0])):
                    continue
                row.update(recommended_from_native_mate_axis=True,axis_evidence=dict(
                    scope=scope,mate_kind=mate_kind,occurrence=layer['instance'],
                    native_feature_id=pin['native_feature_id'],
                    shared_document_instances=layer['shared_document_instances'],
                    flexible_branch_count=len(flex_layers),
                    solve_required=True,degrees_of_freedom_status='unknown',write_authorized=False))
                row['reason']+=' 两侧铰轴在该柔性实例中与此轴线重合。仍须核对角度限位及支链运动。'
        # 1-hop coaxial bearing chain: moving -- mid -- reference on the exact same 3D line
        for row in rows:
            if row.get('recommended_from_native_mate_axis'):
                continue
            mov,ref=row['component_name'],row['reference_name']
            if not (mov.startswith(prefix) and ref.startswith(prefix)) or mov==ref:
                continue
            mids_mov={next(iter(o-{mov})): p for o,ax,p in valid_pins if mov in o and ref not in o and _line_matches(row['drive'],ax)}
            mids_ref={next(iter(o-{ref})): p for o,ax,p in valid_pins if ref in o and mov not in o and _line_matches(row['drive'],ax)}
            shared_mids=sorted(set(mids_mov)&set(mids_ref))
            if shared_mids:
                mid=shared_mids[0]
                row.update(recommended_from_native_mate_axis=True,axis_evidence=dict(
                    scope='coaxial_bearing_chain_in_selected_flexible_occurrence',
                    mate_kind='coaxial_bearing_chain',occurrence=layer['instance'],
                    native_feature_id=mids_mov[mid]['native_feature_id'],
                    via_component=mid,
                    shared_document_instances=layer['shared_document_instances'],
                    flexible_branch_count=len(flex_layers),
                    solve_required=True,degrees_of_freedom_status='unknown',write_authorized=False))
                row['reason']+=' 转轴经由同轴轴承链与固定基准在此轴线重合。仍须核对支链运动。'


def unit(value):
    if not isinstance(value,(list,tuple)) or len(value)!=3 or any(type(x) not in (int,float) or not math.isfinite(x) for x in value):return None
    length=math.sqrt(sum(x*x for x in value))
    return [x/length for x in value] if length>1e-12 else None


def parallel(a,b):return a is not None and b is not None and abs(sum(x*y for x,y in zip(a,b)))>=1-1e-7


def annotate_linear_axes(rows,mates):
    """Keep all candidates/IDs; prefer a unique axis hinted by healthy concentric mates.

    Uses already inspected native mate geometry, including the moving body's
    own reference. A neighboring body may move too: this is a local joint hint,
    not proof that the requested global/relative motion is feasible. No trials,
    extra geometry scans, suppression or automatic fallback are performed.
    """
    for row in rows:
        moving=row['drive']['component_id'];hints=[]
        for mate in mates:
            if mate.get('type_name')!='swMateCONCENTRIC' or mate.get('error')!=0 or mate.get('warning'):continue
            entities=mate.get('entities',[])
            if len(entities)!=2:continue
            own=[e for e in entities if e.get('component_id')==moving]
            if len(own)!=1:continue
            other=next(e for e in entities if e is not own[0])
            if not other.get('component_id') or other['component_id']==moving:continue
            a=own[0].get('geometry') or {};b=other.get('geometry') or {}
            if a.get('kind')!='cylindrical_axis' or b.get('kind')!='cylindrical_axis':continue
            first=unit(a.get('axis_global'));second=unit(b.get('axis_global'))
            if not parallel(first,second):continue
            hints.append({'mate_name':mate.get('name'),'native_feature_id':mate.get('native_feature_id'),
                'moving_component_id':moving,'other_instance':other.get('instance'),'axis_global':first})
        consistent=bool(hints) and all(parallel(hints[0]['axis_global'],h['axis_global']) for h in hints)
        aligned=consistent and parallel(unit(row.get('axis_global')),hints[0]['axis_global'])
        row['axis_evidence']={'scope':'healthy_native_concentric_mate_axes_local_joint_hint_only',
            'native_mate_axes':hints,'mate_axis_hints_consistent':consistent,
            'parallel_to_native_mate_axis_hint':bool(aligned),'degrees_of_freedom_status':'unknown',
            'solve_required':True,'nonparallel_does_not_prove_blocked':True}
        row['recommended_from_native_mate_axis']=bool(aligned)
        if aligned:row['reason']+=' 该方向与已观测同轴配合的原生轴线一致，优先作为直线试算线索；相邻件可能共同运动，仍须验证，不按世界坐标字母猜纵向。'
    return rows
