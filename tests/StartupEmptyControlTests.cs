// Compile the production empty-instance exit guard without CAD/interop.
using System;
using System.Web.Script.Serialization;
namespace SolidWorks.Interop.sldworks {
    public interface IModelDoc2 { string GetPathName(); string GetTitle(); int GetType(); }
}
class Document : SolidWorks.Interop.sldworks.IModelDoc2 {
    public string GetPathName(){return "C:\\owned-runtime\\case.SLDASM";}
    public string GetTitle(){return "case";}
    public new int GetType(){return 2;}
}
public class FakeSw {
    public bool StartupProcessCompleted=true,CommandInProgress;
    public int GetDocumentCount(){return Documents.Length;}
    public bool Visible;public object[] Documents=new object[0];public int Exits,Reads;
    public int GetProcessID(){return 42;}
    public string RevisionNumber(){return "stub";}
    public object GetDocuments(){Reads++;return Documents;}
    public void ExitApp(){Exits++;}
}
public partial class Cad {
    public FakeSw Sw=new FakeSw();public string Root;
    public static JavaScriptSerializer Json=new JavaScriptSerializer();
    public Cad(string root){Root=root;}
    public object RenderSavedStudy(){throw new InvalidOperationException("EMPTY_GUARD_DISPATCHED_PLAYBACK");}
    public object ScissorCycle(){throw new InvalidOperationException();}
    public object SolveRadialSlotCycle(){throw new InvalidOperationException("EMPTY_GUARD_DISPATCHED_RADIAL_CYCLE");}
    public void CloseUserDocuments(string[] paths){throw new Exception("MUST_NOT_CLOSE_ANY_DOCUMENT");}
}
class StartupEmptyControlTests {
    static StartupJournal.Item Item(string cls,string text,int id) {
        return new StartupJournal.Item{Class=cls,Text=text,Id=id,Active=true};
    }
    static void CheckNotice() {
        var dialog=Item("#32770","SOLIDWORKS Design",0);
        var ok=Item("Button",StartupJournal.Ok,2);
        var icon=Item("Static","",20);
        var text=Item("Static",StartupJournal.Notice,65535);
        var controls=new[]{ok,icon,text};
        if(!StartupJournal.Match(dialog,controls))throw new Exception("known journal message not matched");
        if(StartupJournal.Match(dialog,new[]{ok,text})||
           StartupJournal.Match(dialog,new[]{ok,icon,text,Item("Button","Cancel",1)})||
           StartupJournal.Match(dialog,new[]{ok,icon,Item("Static",text.Text+"?",65535)})||
           StartupJournal.Match(dialog,new[]{Item("Button",ok.Text,1),icon,text})||
           StartupJournal.Match(dialog,new[]{Item("Button","Cancel",2),icon,text})||
           StartupJournal.Match(Item("#32770","Other",0),controls)||
           StartupJournal.Match(Item("Other",dialog.Text,0),controls))
            throw new Exception("unexpected dialog accepted");
        ok.Active=false;
        if(StartupJournal.Match(dialog,controls))throw new Exception("inactive control accepted");
        var empty=new Cad("test");
        var result=Cad.Json.Serialize(empty.AcceptanceControl("empty",42));
        if(!result.Contains("\"startup_completed\":true")||!result.Contains("\"journal_notice_ack_attempted\":false"))
            throw new Exception(result);
        empty.Sw.Documents=new object[]{new Document()};
        empty.Sw.StartupProcessCompleted=false;
        try{empty.AcceptanceControl("empty",42);throw new Exception("unexpected document accepted");}
        catch(Exception e){if(e.Message!="OWNED_INSTANCE_NOT_EMPTY")throw;}
    }
    static int Main(){
        Console.OutputEncoding = new System.Text.UTF8Encoding(false);
        CheckNotice();
        var empty=new Cad("C:\\owned-runtime");empty.AcceptanceControl("exit_empty",42);
        if(empty.Sw.Exits!=1)throw new Exception("Empty owned instance did not exit");
        var occupied=new Cad("C:\\owned-runtime");occupied.Sw.Documents=new object[]{new Document()};
        try{occupied.AcceptanceControl("exit_empty",42);throw new Exception("Document not refused");}
        catch(Exception e){if(e.Message!="OWNED_INSTANCE_NOT_EMPTY_REFUSE_EXIT")throw;}
        if(occupied.Sw.Exits!=0)throw new Exception("Opened document instance exited");
        var wrong=new Cad("C:\\owned-runtime");
        try{wrong.AcceptanceControl("exit_empty",43);throw new Exception("Wrong PID not refused");}
        catch(Exception e){if(e.Message!="OWNED_PID_MISMATCH")throw;}
        if(wrong.Sw.Reads!=0||wrong.Sw.Exits!=0)throw new Exception("Wrong PID was touched");
        Console.WriteLine("3 native empty-exit guard cases passed; CAD not loaded");return 0;
    }
}
