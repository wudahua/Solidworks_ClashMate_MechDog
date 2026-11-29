using System;
using System.Collections.Generic;
using System.Web.Script.Serialization;
class ConnectionTargetWireFixture {
    sealed class Trial {
        public Dictionary<string,double[]> before {get;set;}
        public Dictionary<string,double[]> after {get;set;}
        public double[] target {get;set;}
    }
    static int Main(string[] args) {
        Console.OutputEncoding = new System.Text.UTF8Encoding(false);
        string request=Console.In.ReadToEnd();
        var json=new JavaScriptSerializer();
        if(args.Length==1&&args[0]=="trial-budget") {
            var trial=json.Deserialize<Trial>(request);
            Console.WriteLine(json.Serialize(PoseValidation.ConnectionTrialBudgetFailure(trial.before,trial.after,"moving",trial.target)));
            return 0;
        }
        var target=json.Deserialize<double[]>(request);
        Console.WriteLine(json.Serialize(new{request_target_sha256=ConnectionRequestFingerprint.Hash(request),target=target}));
        return 0;
    }
}
