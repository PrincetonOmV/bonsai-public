"use client"

import { useState } from "react"
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import { updateResearchConsent } from "@/lib/api"

interface ResearchConsentDialogProps {
  open: boolean
  onComplete: (consented: boolean) => void
}

export function ResearchConsentDialog({ open, onComplete }: ResearchConsentDialogProps) {
  const [isSubmitting, setIsSubmitting] = useState(false)

  const handleConsent = async (consent: boolean) => {
    setIsSubmitting(true)
    try {
      await updateResearchConsent(consent)
      onComplete(consent)
    } catch {
      onComplete(consent)
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={() => {}}>
      <DialogContent
        className="sm:max-w-[540px] max-h-[85vh] flex flex-col gap-0 p-0 [&>button]:hidden overflow-hidden"
        onPointerDownOutside={(e) => e.preventDefault()}
        onEscapeKeyDown={(e) => e.preventDefault()}
      >
        {/* Fixed header */}
        <div className="px-6 pt-6 pb-4 shrink-0">
          <DialogHeader>
            <DialogTitle className="text-lg font-semibold text-gray-900">
              Data Consent Form
            </DialogTitle>
            <DialogDescription className="text-sm text-gray-600 leading-relaxed pt-1">
              Princeton University
            </DialogDescription>
          </DialogHeader>
        </div>

        <Separator />

        {/* Scrollable body */}
        <div className="overflow-y-auto flex-1 min-h-0 overscroll-contain">
          <div className="px-6 py-5 space-y-4 text-[13px] text-gray-600 leading-relaxed">
            <div>
              <h3 className="font-semibold text-gray-900 text-sm mb-0.5">Title of Research:</h3>
              <p>Data Donation for Understanding Custom-made Feeds on Bluesky</p>
            </div>

            <div>
              <h3 className="font-semibold text-gray-900 text-sm mb-0.5">Principal Investigator:</h3>
              <p>Manoel Horta Ribeiro</p>
            </div>

            <div>
              <h3 className="font-semibold text-gray-900 text-sm mb-0.5">
                Principal Investigator&apos;s Department:
              </h3>
              <p>Department of Computer Science</p>
            </div>

            <div>
              <h3 className="font-semibold text-gray-900 text-sm mb-1">Key Information about the Study</h3>
              <ul className="list-disc pl-5 space-y-1.5">
                <li>
                  Informed consent: Your informed consent is being sought for research. Participation is
                  voluntary, and you may opt in or opt out at any time.
                </li>
                <li>
                  Purpose of research: This study seeks to understand how users create and interact with
                  custom, user-curated feeds on Bluesky. We aim to study the types of feeds users create and
                  the content shown within those feeds.
                </li>
                <li>
                  Expected Duration: Participation is expected to last for as long as you choose to use the
                  tool. Anonymized, non-personally identifiable data may be collected each time you create
                  or view a custom feed during your normal use.
                </li>
              </ul>
            </div>

            <div>
              <h3 className="font-semibold text-gray-900 text-sm mb-1">Procedures:</h3>
              <p className="mb-1.5">
                If you choose to participate, the study will not require any additional tasks beyond your
                normal use of the tool. Specifically:
              </p>
              <ul className="list-disc pl-5 space-y-1">
                <li>
                  When you create a custom feed using a prompt, the system may record the prompt you
                  entered.
                </li>
                <li>
                  The system may record the posts that are shown to you in response to that prompt.
                </li>
                <li>
                  The system may record basic usage information, such as how many feeds you create.
                </li>
              </ul>
              <p className="mt-1.5">
                All data collection occurs automatically in the background while you use the tool. Your data
                will be anonymized before analysis and will not include anything personally identifiable. No
                additional surveys, downloads, or actions are required.
              </p>
            </div>

            <div>
              <h3 className="font-semibold text-gray-900 text-sm mb-1">Risks:</h3>
              <p>
                There are no reasonably foreseeable risks or discomforts from opting in or out of this data
                donation. Even after opting in, you can opt out at any time, after which no new data will be
                collected. To opt out later, email{" "}
                <a
                  href="mailto:contact@getbonsai.org"
                  className="text-blue-600 hover:text-blue-700 underline"
                >
                  contact@getbonsai.org
                </a>
              </p>
            </div>

            <div>
              <h3 className="font-semibold text-gray-900 text-sm mb-1">
                Benefits to the subject or to others:
              </h3>
              <p>
                You may benefit from reflecting on your social media habits and experiencing a more tailored
                Bluesky feed. The broader societal benefit is a better understanding of user-centered feed
                customization and its implications for platform design, transparency, and digital well-being.
              </p>
            </div>

            <div>
              <h3 className="font-semibold text-gray-900 text-sm mb-1">Compensation</h3>
              <p>You will not be compensated for opting in or out of this data donation.</p>
            </div>

            <div>
              <h3 className="font-semibold text-gray-900 text-sm mb-1">Who to Contact with Questions</h3>
              <p>
                Principal investigator: Manoel Horta Ribeiro (
                <a
                  href="mailto:manoel@cs.princeton.edu"
                  className="text-blue-600 hover:text-blue-700 underline"
                >
                  manoel@cs.princeton.edu
                </a>
                )
              </p>
              <p>
                Broader Team:{" "}
                <a
                  href="mailto:contact@getbonsai.org"
                  className="text-blue-600 hover:text-blue-700 underline"
                >
                  contact@getbonsai.org
                </a>
              </p>
              <p>
                If you have questions regarding your rights as a research subject, or if problems arise that
                you do not feel you can discuss with the Investigator, please contact the Institutional Review
                Board at: Assistant Director, Research Integrity and Assurance / Phone: (609) 258-8543 /
                Email:{" "}
                <a
                  href="mailto:irb@princeton.edu"
                  className="text-blue-600 hover:text-blue-700 underline"
                >
                  irb@princeton.edu
                </a>
              </p>
            </div>

            <div>
              <h3 className="font-semibold text-gray-900 text-sm mb-1">Summary:</h3>
              <p>I understand the information that was presented and that:</p>
              <ul className="list-disc pl-5 space-y-1 mt-1.5">
                <li>My participation is voluntary.</li>
                <li>
                  Refusal to participate will involve no penalty or loss of benefits to which I am otherwise
                  entitled.
                </li>
                <li>
                  I may discontinue participation at any time without penalty or loss of benefits.
                </li>
                <li>
                  I do not waive any legal rights or release Princeton University or its agents from
                  liability for negligence.
                </li>
              </ul>
              <p className="mt-1.5">
                By clicking &ldquo;I consent&rdquo;, I hereby give my consent to opt in to the collection and
                use of my anonymized usage data for research purposes as described above.
              </p>
            </div>
          </div>
        </div>

        <Separator />

        {/* Fixed footer with buttons */}
        <div className="px-6 py-4 shrink-0 flex gap-3">
          <Button
            variant="outline"
            onClick={() => handleConsent(false)}
            disabled={isSubmitting}
            className="flex-1"
          >
            No thanks
          </Button>
          <Button
            onClick={() => handleConsent(true)}
            disabled={isSubmitting}
            className="flex-1 bg-blue-500 hover:bg-blue-600 text-white"
          >
            {isSubmitting ? "Saving..." : "I consent"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}
