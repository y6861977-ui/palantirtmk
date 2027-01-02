import axios from "axios";
import i18n from "i18next";

const KEY = "toast.save.error.restrictedModels";

type RestrictedModelRefusal = {
  message?: string;
  restricted_features?: string[];
};

/**
 * Put the refusal of the model licence policy into the user's language.
 *
 * Every settings page shows the message of a failed request as it came, so it
 * is replaced here once. The server's own text stays when the translations are
 * not loaded or a newer server names a feature this page does not know.
 */
export function translateModelRefusal(data: unknown) {
  const refusal = data as RestrictedModelRefusal | undefined;
  const features = refusal?.restricted_features;

  if (
    !refusal ||
    !Array.isArray(features) ||
    !features.length ||
    !features.every((feature) =>
      i18n.exists(`${KEY}.features.${feature}`, { ns: "common" }),
    )
  ) {
    return;
  }

  refusal.message = i18n.t(`${KEY}.message`, {
    ns: "common",
    features: features
      .map((feature) => i18n.t(`${KEY}.features.${feature}`, { ns: "common" }))
      .join(", "),
  });
}

axios.interceptors.response.use(undefined, (error) => {
  translateModelRefusal(error?.response?.data);
  return Promise.reject(error);
});
