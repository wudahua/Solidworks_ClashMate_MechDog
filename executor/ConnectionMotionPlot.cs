using System;
using System.Linq;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swmotionstudy;

public partial class Cad {
    sealed class ConnectionMotionPlot {
        public string study {get;set;}
        public int plot_id {get;set;}
        public string plot_name {get;set;}
    }

    IFeature[] ConnectionMotionPlots(IMotionStudy study) {
        if(study==null||study.IsPlaying||study.StudyType!=4)
            throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","无法确认历史 Motion 算例。");
        var results=study.GetResults(study.StudyType) as ICosmosMotionStudyResults;
        if(results==null)throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","无法读取原生 Motion 曲线清单。");
        return (results.GetPlotFeatures() as object[]??new object[0]).OfType<IFeature>().ToArray();
    }

    IFeature FindConnectionMotionPlot(IFeature[] plots,ConnectionMotionPlot binding) {
        var plot=plots.SingleOrDefault(p=>p.GetID()==binding.plot_id&&p.GetTypeName2()=="SimPlotFeature");
        if(plot==null||plot.Name!=binding.plot_name)
            throw new CadFault("CONNECTION_PLAN_STALE","历史曲线的身份或名称改变。");
        return plot;
    }

    object RemoveConnectionMotionPlot(UserModel m,IModelDoc2 doc,string studyName,int plotId,string plotName) {
        PrepareConnectionModelScope(m,doc);
        var poses=Transforms(doc);var mateParams=ImportMateParameters(doc);
        var fixedBefore=UserComponents(doc).ToDictionary(c=>c.Name2,c=>c.IsFixed());
        var studyStates=Json.Serialize(StudyStates(doc));
        var manager=(IMotionStudyManager)doc.Extension.GetMotionStudyManager();
        var study=manager.GetMotionStudy(studyName) as IMotionStudy;
        var plots=ConnectionMotionPlots(study);
        var plot=FindConnectionMotionPlot(plots,new ConnectionMotionPlot{study=studyName,plot_id=plotId,plot_name=plotName});
        var originalPlotIds=plots.Select(p=>p.GetID()).OrderBy(x=>x).ToArray();
        if(!study.Activate()||!study.IsActive)throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","Cannot activate plot's study.");
        doc.ClearSelection2(true);
        try {
            if(!plot.Select2(false,0))throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","Native selection refused for identified plot.");
            var selection=(ISelectionMgr)doc.SelectionManager;
            var selected=selection.GetSelectedObject6(1,-1) as IFeature;
            if(selection.GetSelectedObjectCount2(-1)!=1||selected==null||selected.GetID()!=plotId)
                throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","Native plot selection identity could not be verified.");
            if(!doc.Extension.DeleteSelection2(0))
                throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","Native API refused to remove identified plot.");
        } finally {doc.ClearSelection2(true);}
        string tab=ConnectionModelTab();
        if(Names(manager).Contains(tab)||!manager.ActivateMotionStudy(tab)||StudyStates(doc).Any(v=>v.active))
            throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","Cannot return to original Model tab.");
        var afterPlots=ConnectionMotionPlots(study);
        if(!afterPlots.Select(p=>p.GetID()).OrderBy(x=>x).SequenceEqual(originalPlotIds.Where(x=>x!=plotId)))
            throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","Unexpected plot inventory after removal.");
        var after=Transforms(doc);
        if(poses.Count!=after.Count||poses.Any(v=>!after.ContainsKey(v.Key)||!PoseValidation.Matches(v.Value,after[v.Key]))||
            mateParams!=ImportMateParameters(doc)||studyStates!=Json.Serialize(StudyStates(doc))||
            UserComponents(doc).Any(c=>!fixedBefore.ContainsKey(c.Name2)||fixedBefore[c.Name2]!=c.IsFixed()))
            throw new CadFault("CONNECTION_EVIDENCE_FAILED","Removing one plot changed study clocks or mechanical model.");
        RequireConnectionRebuild(doc,"model_rebuild_after_removing_one_plot","Plot removal did not restore rebuild.");
        after=Transforms(doc);
        if(poses.Count!=after.Count||poses.Any(v=>!after.ContainsKey(v.Key)||!PoseValidation.Matches(v.Value,after[v.Key]))||
            mateParams!=ImportMateParameters(doc)||studyStates!=Json.Serialize(StudyStates(doc)))
            throw new CadFault("CONNECTION_EVIDENCE_FAILED","Rebuild changed audited mechanical or study state.");
        return new{removed_plot_id=plotId,removed_plot_name=plotName,study=studyName,study_states_preserved=true,mate_parameters_preserved=true};
    }
}
