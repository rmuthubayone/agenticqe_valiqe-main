using System;
using NUnit.Framework;
using NUnit.Framework.Interfaces;

namespace Selfheal
{
    /// <summary>
    /// selfheal in an NUnit run, in one line in any file of the test project:
    ///
    ///     [assembly: Selfheal.SelfHeal]
    ///
    /// When the run starts, Playwright's Locator is reached (PlaywrightHooks); each test's start and result are
    /// told to the engine (Run); when the run ends, the report is written. Tests run one at a time in a test process
    /// (NUnit's default): a parallel run ([Parallelizable]) is not told apart.
    /// </summary>
    [AttributeUsage(AttributeTargets.Assembly | AttributeTargets.Class)]
    public sealed class SelfHealAttribute : Attribute, ITestAction
    {
        public ActionTargets Targets => ActionTargets.Test | ActionTargets.Suite;

        public void BeforeTest(ITest test)
        {
            if (Run.Off) return;
            PlaywrightHooks.Install();
            if (test.IsSuite) return;
            var className = test.ClassName ?? "";
            var simple = className.Substring(className.LastIndexOf('.') + 1);
            Run.StartTest(new Run.Test
            {
                Key = test.Id, Suite = Run.SuiteOf(className, simple), Name = test.Name, Source = Run.SourceOf(simple),
            });
        }

        public void AfterTest(ITest test)
        {
            if (Run.Off) return;
            if (!test.IsSuite)
            {
                var result = TestContext.CurrentContext.Result;
                bool failed = result.Outcome.Status == TestStatus.Failed;
                Run.EndTest(failed, failed ? result.Message : "");
                return;
            }
            if (test.TestType == "Assembly") Run.Close();      // the run's last suite: the report
        }
    }
}
